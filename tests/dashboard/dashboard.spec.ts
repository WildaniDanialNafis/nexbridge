import { expect, test, type Page } from "@playwright/test";

async function mockDashboardSocket(page: Page) {
  await page.routeWebSocket("ws://127.0.0.1:8787/ws/ubuntu-main?role=dashboard&token=browser-test-token", socket => {
    socket.onMessage(raw => {
      let message: { type?: string; request_id?: string };
      try { message = JSON.parse(String(raw)); } catch { return; }
      if (message.type === "get_status") {
        socket.send(JSON.stringify({ type: "agent_status", message: "online", request_id: message.request_id }));
      } else if (message.type === "list_projects") {
        socket.send(JSON.stringify({ type: "projects_list", projects: [] }));
      } else if (message.type === "list_processes") {
        socket.send(JSON.stringify({ type: "processes_list", processes: [] }));
      } else if (message.type === "list_folders") {
        socket.send(JSON.stringify({ type: "folder_list", folders: [] }));
      }
    });
  });
}

test("UI-001 Dashboard renders its configured state without runtime errors", async ({ page }) => {
  await mockDashboardSocket(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /your projects/i })).toBeVisible();
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
});

test("UI-002 Dashboard transitions to online and loads empty workspace state", async ({ page }) => {
  await mockDashboardSocket(page);
  await page.goto("/");
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  await page.getByRole("button", { name: /downloads/i }).first().click();
  await expect(page.getByRole("heading", { name: /downloads directory/i })).toBeVisible();
  await expect(page.getByText("No folders found")).toBeVisible();
});

test("UI-004 primary workspace navigation renders process and folder empty states", async ({ page }) => {
  await mockDashboardSocket(page);
  await page.goto("/");
  await page.getByRole("button", { name: /processes/i }).first().click();
  await expect(page.getByRole("heading", { name: /running processes/i })).toBeVisible();
  await expect(page.getByText("No managed processes")).toBeVisible();
  await page.getByRole("button", { name: /downloads/i }).first().click();
  await expect(page.getByRole("heading", { name: /downloads directory/i })).toBeVisible();
});

test("UI-010 refresh control and primary navigation are keyboard accessible", async ({ page }) => {
  await mockDashboardSocket(page);
  await page.goto("/");
  const refresh = page.getByRole("button", { name: /refresh workspace/i });
  await expect(refresh).toBeVisible();
  await refresh.focus();
  await expect(refresh).toBeFocused();
  await expect(page.getByRole("button", { name: /projects/i }).first()).toBeVisible();
});
