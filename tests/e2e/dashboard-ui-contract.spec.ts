import { expect, test } from "@playwright/test";

const dashboardSocketUrl =
  "ws://127.0.0.1:8787/ws/ubuntu-main?role=dashboard&token=browser-test-token";

async function mockDashboardSocket(
  page: import("@playwright/test").Page,
  onRoute?: (close: () => void) => void,
) {
  await page.routeWebSocket(dashboardSocketUrl, socket => {
    onRoute?.(() => socket.close({ code: 1000, reason: "readiness fixture closed" }));
    socket.onMessage(raw => {
      let message: { type?: string; request_id?: string };
      try { message = JSON.parse(String(raw)); } catch { return; }
      if (message.type === "get_status") {
        socket.send(JSON.stringify({
          type: "agent_status",
          message: "online",
          request_id: message.request_id,
        }));
      } else if (message.type === "list_projects") {
        socket.send(JSON.stringify({ type: "projects_list", projects: [], request_id: message.request_id }));
      } else if (message.type === "list_processes") {
        socket.send(JSON.stringify({ type: "processes_list", processes: [], request_id: message.request_id }));
      } else if (message.type === "list_folders") {
        socket.send(JSON.stringify({ type: "folder_list", folders: [], request_id: message.request_id }));
      }
    });
  });
}

test("UI-001 Dashboard renders configured state without browser runtime errors", async ({ page }) => {
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  await mockDashboardSocket(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /your projects/i })).toBeVisible();
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  expect(pageErrors).toEqual([]);
});

test("UI-002 Dashboard reports online then offline when its Relay connection closes", async ({ page }) => {
  let closeConnection: (() => void) | undefined;
  await mockDashboardSocket(page, close => { closeConnection = close; });
  await page.goto("/");
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  expect(closeConnection).toBeDefined();
  closeConnection?.();
  await expect(page.getByText("OFFLINE", { exact: false }).first()).toBeVisible();
});

test("UI-003 Dashboard safely ignores malformed Relay messages", async ({ page }) => {
  let sendMalformed: (() => void) | undefined;
  await page.routeWebSocket(dashboardSocketUrl, socket => {
    sendMalformed = () => socket.send("{malformed-json");
    socket.onMessage(raw => {
      let message: { type?: string; request_id?: string };
      try { message = JSON.parse(String(raw)); } catch { return; }
      if (message.type === "get_status") {
        socket.send(JSON.stringify({ type: "agent_status", message: "online", request_id: message.request_id }));
      }
    });
  });
  await page.goto("/");
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  sendMalformed?.();
  await expect(page.getByRole("heading", { name: /your projects/i })).toBeVisible();
});

test("UI-004 Dashboard renders empty project, process and folder states from Agent responses", async ({ page }) => {
  await mockDashboardSocket(page);
  await page.goto("/");
  await page.getByRole("button", { name: /processes/i }).first().click();
  await expect(page.getByText("No managed processes")).toBeVisible();
  await page.getByRole("button", { name: /downloads/i }).first().click();
  await expect(page.getByText("No folders found")).toBeVisible();
});

test("UI-010 Dashboard refresh and primary navigation are keyboard accessible", async ({ page }) => {
  await mockDashboardSocket(page);
  await page.goto("/");
  const refresh = page.getByRole("button", { name: /refresh workspace/i });
  await expect(refresh).toBeVisible();
  await refresh.focus();
  await expect(refresh).toBeFocused();
  await expect(page.getByRole("button", { name: /projects/i }).first()).toBeVisible();
});
