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

test("UI-010 Dashboard keyboard navigation, accessible names and status announcements work", async ({ page }) => {
  await page.routeWebSocket(dashboardSocketUrl, socket => {
    socket.onMessage(raw => {
      let message: { type?: string; request_id?: string };
      try { message = JSON.parse(String(raw)); } catch { return; }
      if (message.type === "get_status") {
        socket.send(JSON.stringify({ type: "agent_status", message: "online", request_id: message.request_id }));
      } else if (message.type === "list_projects") {
        socket.send(JSON.stringify({
          type: "error",
          request_id: message.request_id,
          message: "Accessibility status announcement fixture",
        }));
      } else if (message.type === "list_processes") {
        socket.send(JSON.stringify({ type: "processes_list", processes: [], request_id: message.request_id }));
      } else if (message.type === "list_folders") {
        socket.send(JSON.stringify({ type: "folder_list", folders: [], request_id: message.request_id }));
      }
    });
  });
  await page.goto("/");
  const refresh = page.getByRole("button", { name: "Refresh workspace" });
  await expect(refresh).toBeVisible();
  await refresh.focus();
  await expect(refresh).toBeFocused();
  const projects = page.getByRole("button", { name: /projects/i }).first();
  await expect(projects).toBeVisible();
  await projects.focus();
  await expect(projects).toBeFocused();
  await projects.press("Enter");
  await expect(page.getByRole("status")).toContainText("Accessibility status announcement fixture");
  await expect(page.getByRole("button", { name: "Dismiss" })).toBeVisible();
});


test("UI-005 Dashboard start and stop actions are correlated with Agent process events", async ({ page }) => {
  const received: Array<{ type?: string; request_id?: string; process_id?: string }> = [];
  const processId = "ui-process-0000000000000001";
  await page.routeWebSocket(dashboardSocketUrl, socket => {
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw)) as { type?: string; request_id?: string; project?: string; process_id?: string };
      received.push(message);
      if (message.type === "get_status") {
        socket.send(JSON.stringify({ type: "agent_status", message: "online", request_id: message.request_id }));
      } else if (message.type === "list_projects") {
        socket.send(JSON.stringify({
          type: "projects_list",
          request_id: message.request_id,
          projects: [{
            name: "sample",
            package_name: "sample",
            framework: "Node.js",
            package_manager: "npm",
            dependencies_installed: true,
            scripts: [{ name: "build", command: "echo build" }],
          }],
        }));
      } else if (message.type === "list_processes") {
        socket.send(JSON.stringify({ type: "processes_list", processes: [], request_id: message.request_id }));
      } else if (message.type === "run_script") {
        socket.send(JSON.stringify({
          type: "process_started",
          request_id: message.request_id,
          process_id: processId,
          project: "sample",
          script: "build",
          package_manager: "npm",
          command: "npm run build",
          cwd: "/workspace/sample",
          pid: 4321,
          started_at: new Date().toISOString(),
        }));
      } else if (message.type === "stop_process") {
        socket.send(JSON.stringify({ type: "process_stopped", request_id: message.request_id, process_id: processId }));
      }
    });
  });
  page.on("dialog", dialog => dialog.accept());
  await page.goto("/");
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  await page.getByRole("button", { name: /^Run/ }).click();
  await expect(page.getByText("RUNNING", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByText("STOPPED", { exact: true })).toBeVisible();
  const start = received.find(message => message.type === "run_script");
  const stop = received.find(message => message.type === "stop_process");
  expect(start?.request_id).toBeTruthy();
  expect(stop?.request_id).toBeTruthy();
  expect(stop?.process_id).toBe(processId);
});

test("UI-006 Dashboard approval denial does not send an execution request", async ({ page }) => {
  const received: Array<{ type?: string }> = [];
  await page.routeWebSocket(dashboardSocketUrl, socket => {
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw)) as { type?: string; request_id?: string };
      received.push(message);
      if (message.type === "get_status") {
        socket.send(JSON.stringify({ type: "agent_status", message: "online", request_id: message.request_id }));
      } else if (message.type === "list_projects") {
        socket.send(JSON.stringify({
          type: "projects_list",
          request_id: message.request_id,
          projects: [{
            name: "sample",
            package_name: "sample",
            framework: "Node.js",
            package_manager: "npm",
            dependencies_installed: true,
            scripts: [{ name: "build", command: "echo build" }],
          }],
        }));
      } else if (message.type === "list_processes") {
        socket.send(JSON.stringify({ type: "processes_list", processes: [], request_id: message.request_id }));
      }
    });
  });
  page.on("dialog", dialog => dialog.dismiss());
  await page.goto("/");
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  await page.getByRole("button", { name: /^Run/ }).click();
  await page.waitForTimeout(200);
  expect(received.some(message => message.type === "run_script")).toBe(false);
});

test("UI-007 Git Manager requires confirmation and displays the correlated operation result", async ({ page }) => {
  const received: Array<{ type?: string; request_id?: string; action?: string }> = [];
  await page.routeWebSocket(dashboardSocketUrl, socket => {
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw)) as { type?: string; request_id?: string; action?: string; project?: string };
      received.push(message);
      if (message.type === "get_status") {
        socket.send(JSON.stringify({ type: "agent_status", message: "online", request_id: message.request_id }));
      } else if (message.type === "list_projects") {
        socket.send(JSON.stringify({
          type: "projects_list",
          request_id: message.request_id,
          projects: [{
            name: "sample",
            package_name: "sample",
            framework: "Node.js",
            package_manager: "npm",
            dependencies_installed: true,
            scripts: [],
          }],
        }));
      } else if (message.type === "list_processes") {
        socket.send(JSON.stringify({ type: "processes_list", processes: [], request_id: message.request_id }));
      } else if (message.type === "git_status") {
        socket.send(JSON.stringify({
          type: "git_status",
          request_id: message.request_id,
          project: "sample",
          is_git: true,
          branch: "main",
          upstream: "origin/main",
          ahead: 0,
          behind: 0,
          staged: [],
          modified: [],
          untracked: [],
          remotes: [],
          recent_commits: [],
        }));
      } else if (message.type === "git_action") {
        socket.send(JSON.stringify({
          type: "git_result",
          request_id: message.request_id,
          action: message.action,
          success: true,
          exit_code: 0,
          output: "staged",
        }));
      }
    });
  });
  page.on("dialog", dialog => dialog.accept());
  await page.goto("/");
  await page.locator(".project-tools").getByRole("button", { name: /git manager/i }).click();
  await expect(page.getByText("main", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Stage all" }).click();
  await expect(page.getByText("Git stage_all berhasil.")).toBeVisible();
  const action = received.find(message => message.type === "git_action");
  expect(action?.action).toBe("stage_all");
  expect(action?.request_id).toBeTruthy();
});

test("UI-008 Dashboard keeps process output within its bounded visible ring buffer", async ({ page }) => {
  let sendOutput: (() => void) | undefined;
  const processId = "ui-output-process-0000001";
  await page.routeWebSocket(dashboardSocketUrl, socket => {
    socket.onMessage(raw => {
      const message = JSON.parse(String(raw)) as { type?: string; request_id?: string };
      if (message.type === "get_status") {
        socket.send(JSON.stringify({ type: "agent_status", message: "online", request_id: message.request_id }));
      } else if (message.type === "list_projects") {
        socket.send(JSON.stringify({ type: "projects_list", projects: [], request_id: message.request_id }));
      } else if (message.type === "list_processes") {
        socket.send(JSON.stringify({ type: "processes_list", processes: [], request_id: message.request_id }));
        socket.send(JSON.stringify({
          type: "process_started",
          process_id: processId,
          project: "sample",
          script: "build",
          package_manager: "npm",
          command: "npm run build",
          cwd: "/workspace/sample",
          pid: 4322,
          started_at: new Date().toISOString(),
        }));
        sendOutput = () => {
          for (let index = 0; index < 130; index += 1) {
            socket.send(JSON.stringify({ type: "process_log", process_id: processId, line: `line-${index}` }));
          }
        };
      }
    });
  });
  await page.goto("/");
  await expect(page.getByText("RUNNING", { exact: true })).toBeVisible();
  sendOutput?.();
  await expect(page.getByText("120 lines available")).toBeVisible();
  const outputLines = (await page.locator(".terminal-output pre").textContent())?.split("\n") ?? [];
  expect(outputLines).toHaveLength(120);
  expect(outputLines[0]).toBe("line-10");
  expect(outputLines.at(-1)).toBe("line-129");
});

test("UI-009 Dashboard reconnects and restores online state after Relay interruption", async ({ page }) => {
  test.setTimeout(15_000);
  let connectionCount = 0;
  let closeActiveConnection: (() => void) | undefined;
  await mockDashboardSocket(page, close => {
    connectionCount += 1;
    closeActiveConnection = close;
  });
  await page.goto("/");
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible();
  closeActiveConnection?.();
  await expect(page.getByText("OFFLINE", { exact: false }).first()).toBeVisible();
  await expect(page.getByText("ONLINE", { exact: false }).first()).toBeVisible({ timeout: 10_000 });
  expect(connectionCount).toBeGreaterThanOrEqual(2);
});
