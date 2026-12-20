import { expect, test } from "@playwright/test";

const agentToken = "e2e-agent-token";
const deviceId = "ubuntu-main";

function connectAgent(onMessage?: (event: MessageEvent) => void): Promise<WebSocket> {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(
      `ws://127.0.0.1:8787/ws/${deviceId}?role=agent&token=${agentToken}`,
    );
    // Register the protocol listener before the socket opens. The Worker may
    // send initial list_* requests immediately after the authenticated upgrade.
    if (onMessage) socket.addEventListener("message", onMessage);
    const timeout = setTimeout(() => {
      socket.close();
      reject(new Error("Agent did not connect to local Relay"));
    }, 10_000);
    socket.addEventListener("open", () => {
      clearTimeout(timeout);
      resolve(socket);
    }, { once: true });
    socket.addEventListener("error", () => {
      clearTimeout(timeout);
      reject(new Error("Agent WebSocket connection failed"));
    }, { once: true });
  });
}

test("E2E-001 Dashboard observes the authenticated Agent through the real local Worker", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /your projects/i })).toBeVisible();
  const agent = await connectAgent();
  try {
    await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  } finally {
    agent.close();
  }
});

test("E2E-002 Dashboard folder refresh handles a simulated Agent peer through the real local Worker", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /your projects/i })).toBeVisible();
  const received: string[] = [];
  const agent = await connectAgent(event => {
    let message: { type?: string; request_id?: string };
    try { message = JSON.parse(String(event.data)); } catch { return; }
    if (typeof message.type !== "string") return;
    received.push(message.type);
    if (message.type === "list_folders") {
      (event.currentTarget as WebSocket).send(JSON.stringify({
        type: "folder_list",
        request_id: message.request_id,
        folders: [],
      }));
    }
    if (message.type === "list_projects") {
      (event.currentTarget as WebSocket).send(JSON.stringify({
        type: "projects_list",
        request_id: message.request_id,
        projects: [],
      }));
    }
    if (message.type === "list_processes") {
      (event.currentTarget as WebSocket).send(JSON.stringify({
        type: "processes_list",
        request_id: message.request_id,
        processes: [],
      }));
    }
  });
  try {
    await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
    await page.getByRole("button", { name: /downloads/i }).first().click();
    await expect(page.getByRole("heading", { name: /downloads directory/i })).toBeVisible();
    await expect(page.getByText("No folders found")).toBeVisible();
    expect(received).toContain("list_folders");
    expect(received).toContain("list_projects");
    expect(received).toContain("list_processes");
  } finally {
    agent.close();
  }
});
