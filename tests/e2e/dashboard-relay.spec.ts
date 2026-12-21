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


test("E2E-006 Dashboard restores Agent status and process state after reconnect without duplicate events", async ({ page }) => {
  const process = {
    process_id: "e2e-reconnect-process-00000001",
    project: "demo",
    script: "e2e",
    package_manager: "npm",
    command: "npm run e2e",
    cwd: "/workspace/demo",
    pid: 4312,
    started_at: "2026-12-21T00:00:00.000Z",
    status: "running" as const,
    exit_code: null,
    kind: "script" as const,
  };
  const respond = (socket: WebSocket, event: MessageEvent) => {
    let message: { type?: string; request_id?: string };
    try { message = JSON.parse(String(event.data)); } catch { return; }
    if (message.type === "list_projects") {
      socket.send(JSON.stringify({ type: "projects_list", request_id: message.request_id, projects: [] }));
    } else if (message.type === "list_processes") {
      socket.send(JSON.stringify({ type: "processes_list", request_id: message.request_id, processes: [process] }));
    } else if (message.type === "list_folders") {
      socket.send(JSON.stringify({ type: "folder_list", request_id: message.request_id, folders: [] }));
    }
  };

  await page.goto("/");
  const firstAgent = await connectAgent(event => respond(event.currentTarget as WebSocket, event));
  try {
    await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
    firstAgent.send(JSON.stringify({ type: "process_started", ...process }));
    firstAgent.send(JSON.stringify({ type: "process_started", ...process }));
    await page.getByRole("button", { name: /processes/i }).first().click();
    await expect(page.locator(".process-card")).toHaveCount(1);

    const offline = page.getByText("OFFLINE", { exact: false }).first();
    firstAgent.close();
    await expect(offline).toBeVisible();

    const replacementRequests: string[] = [];
    const replacement = await connectAgent(event => {
      let message: { type?: string; request_id?: string };
      try { message = JSON.parse(String(event.data)); } catch { return; }
      if (typeof message.type === "string") replacementRequests.push(message.type);
      respond(event.currentTarget as WebSocket, event);
    });
    try {
      await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
      await expect.poll(() => replacementRequests.filter(type => type === "list_processes").length).toBe(1);
      await expect(page.locator(".process-card")).toHaveCount(1);
    } finally {
      replacement.close();
    }
  } finally {
    if (firstAgent.readyState === WebSocket.OPEN) firstAgent.close();
  }
});


test("E2E-003 Dashboard receives package execution status and output through authenticated Relay", async ({ page }) => {
  await page.goto("/");
  const agent = await connectAgent(event => {
    const socket = event.currentTarget as WebSocket;
    let message: { type?: string; request_id?: string };
    try { message = JSON.parse(String(event.data)); } catch { return; }
    if (message.type === "list_projects") {
      socket.send(JSON.stringify({ type: "projects_list", request_id: message.request_id, projects: [] }));
    } else if (message.type === "list_processes") {
      socket.send(JSON.stringify({ type: "processes_list", request_id: message.request_id, processes: [] }));
    } else if (message.type === "list_folders") {
      socket.send(JSON.stringify({ type: "folder_list", request_id: message.request_id, folders: [] }));
    }
  });
  try {
    await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
    const processId = "e2e-package-result-00000001";
    agent.send(JSON.stringify({
      type: "process_started",
      process_id: processId,
      project: "demo",
      script: "e2e",
      package_manager: "npm",
      command: "npm run e2e",
      cwd: "/workspace/demo",
      pid: 4313,
      started_at: "2026-12-21T00:00:00.000Z",
      kind: "script",
    }));
    agent.send(JSON.stringify({
      type: "process_log",
      process_id: processId,
      line: "full-service-graph-e2e-ok",
    }));
    agent.send(JSON.stringify({
      type: "process_exit",
      process_id: processId,
      status: "completed",
      exit_code: 0,
    }));
    await page.getByRole("button", { name: /processes/i }).first().click();
    await expect(page.locator(".process-card")).toHaveCount(1);
    await expect(page.getByText("COMPLETED", { exact: true })).toBeVisible();
    await page.locator(".terminal-output summary").click();
    await expect(page.getByText("full-service-graph-e2e-ok", { exact: true })).toBeVisible();
  } finally {
    agent.close();
  }
});
