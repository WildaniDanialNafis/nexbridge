import test, { before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { request } from "node:http";
import { once } from "node:events";
import { execFileSync } from "node:child_process";
import { createRequestId, resolveWebSocketUrl } from "../lib/bridge-utils.mjs";
import { selectLanAddresses } from "../lib/lan-address.mjs";

const port = 8791;
const base = `http://127.0.0.1:${port}`;
const agentToken = "test-agent-token";
const dashboardToken = "test-dashboard-token";
let processHandle;
let output = "";

async function waitForServer() {
  const deadline = Date.now() + 90_000;
  while (Date.now() < deadline) {
    if (processHandle.exitCode !== null) throw new Error(`Wrangler exited early:\n${output}`);
    try {
      const response = await fetch(base);
      if (response.ok) return;
    } catch { /* server is still starting */ }
    await new Promise(resolve => setTimeout(resolve, 500));
  }
  throw new Error(`Wrangler did not become ready:\n${output}`);
}

function requestUpgrade(path, extraHeaders = {}) {
  return new Promise((resolve, reject) => {
    const req = request({
      hostname: "127.0.0.1",
      port,
      path,
      method: "GET",
      headers: { Connection: "Upgrade", Upgrade: "websocket", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version": "13", ...extraHeaders },
    }, response => {
      response.resume();
      resolve(response.statusCode);
    });
    req.setTimeout(5_000, () => req.destroy(new Error("Worker upgrade request timed out")));
    req.once("upgrade", (response, socket) => {
      socket.destroy();
      resolve(response.statusCode);
    });
    req.once("error", reject);
    req.end();
  });
}

function connect(role, token, device = "runtime-test-device") {
  return new WebSocket(`ws://127.0.0.1:${port}/ws/${device}?role=${role}&token=${token}`);
}

function nextMessage(socket, predicate = () => true, timeout = 8_000) {
  return new Promise((resolve, reject) => {
    const cleanup = () => {
      clearTimeout(timer);
      socket.removeEventListener("message", onMessage);
      socket.removeEventListener("close", onClose);
      socket.removeEventListener("error", onError);
    };
    const finish = (callback, value) => {
      cleanup();
      callback(value);
    };
    const onMessage = event => {
      let value;
      try { value = JSON.parse(String(event.data)); } catch { return; }
      if (predicate(value)) finish(resolve, value);
    };
    const onClose = event => finish(reject, new Error(`Worker WebSocket closed before expected message (code=${event.code})`));
    const onError = () => finish(reject, new Error("Worker WebSocket errored before expected message"));
    const timer = setTimeout(() => finish(reject, new Error("Timed out waiting for Worker WebSocket message")), timeout);
    socket.addEventListener("message", onMessage);
    socket.addEventListener("close", onClose, { once: true });
    socket.addEventListener("error", onError, { once: true });
  });
}

before(async () => {
  processHandle = spawn("npx", [
    "wrangler", "dev", "--config", "worker/wrangler.toml", "--local",
    "--ip", "127.0.0.1", "--port", String(port),
    "--var", `AGENT_TOKEN:${agentToken}`,
    "--var", `DASHBOARD_TOKEN:${dashboardToken}`,
    "--var", "ALLOW_LOCAL_DASHBOARD_AUTH:true",
  ], { stdio: ["ignore", "pipe", "pipe"], detached: true });
  processHandle.stdout.on("data", chunk => { output += chunk.toString(); });
  processHandle.stderr.on("data", chunk => { output += chunk.toString(); });
  await waitForServer();
});


test("RELAY-001 Worker rejects unsupported roles before creating a Durable Object session", async () => {
  const status = await requestUpgrade(`/ws/runtime-test-device?role=owner&token=${agentToken}`);
  assert.equal(status, 401);
});

test("RELAY-003 Worker keeps Dashboard requests isolated to the matching device room", async () => {
  const agentA = connect("agent", agentToken, "device-a");
  const connectedA = nextMessage(agentA, value => value.type === "connected");
  await connectedA;
  const agentB = connect("agent", agentToken, "device-b");
  const connectedB = nextMessage(agentB, value => value.type === "connected");
  await connectedB;

  const dashboardA = connect("dashboard", dashboardToken, "device-a");
  await nextMessage(dashboardA, value => value.type === "agent_status" && value.message === "online");
  const dashboardB = connect("dashboard", dashboardToken, "device-b");
  await nextMessage(dashboardB, value => value.type === "agent_status" && value.message === "online");

  const routed = nextMessage(agentA, value => value.type === "list_projects" && value.request_id === "device-a-only");
  dashboardA.send(JSON.stringify({ type: "list_projects", request_id: "device-a-only" }));
  await routed;

  const leaked = new Promise(resolve => {
    const timer = setTimeout(() => resolve(false), 250);
    agentB.addEventListener("message", event => {
      try {
        if (JSON.parse(String(event.data)).request_id === "device-a-only") {
          clearTimeout(timer);
          resolve(true);
        }
      } catch { /* Ignore unrelated frames. */ }
    }, { once: true });
  });
  assert.equal(await leaked, false);

  agentA.close();
  agentB.close();
  dashboardA.close();
  dashboardB.close();
});


test("RELAY-008 Worker cleans up replaced Agent sessions and preserves reconnect routing", async () => {
  const agent = connect("agent", agentToken, "reconnect-device");
  await nextMessage(agent, value => value.type === "connected");
  const dashboard = connect("dashboard", dashboardToken, "reconnect-device");
  await nextMessage(dashboard, value => value.type === "agent_status" && value.message === "online");

  const oldAgentClosed = new Promise(resolve => {
    agent.addEventListener("close", event => resolve(event), { once: true });
  });
  const replacement = connect("agent", agentToken, "reconnect-device");
  await nextMessage(replacement, value => value.type === "connected");
  const closeEvent = await oldAgentClosed;
  assert.equal(closeEvent.code, 1012);
  assert.equal(
    await expectNoMatchingMessage(
      dashboard,
      value => value.type === "agent_status" && value.message === "offline",
    ),
    true,
  );

  const routed = nextMessage(
    replacement,
    value => value.type === "list_projects" && value.request_id === "replacement-agent-only",
  );
  dashboard.send(JSON.stringify({ type: "list_projects", request_id: "replacement-agent-only" }));
  await routed;

  const offline = nextMessage(dashboard, value => value.type === "agent_status" && value.message === "offline");
  replacement.close();
  await offline;
  dashboard.close();
});

after(async () => {
  if (!processHandle || processHandle.exitCode !== null || !processHandle.pid) return;
  try { process.kill(-processHandle.pid, "SIGTERM"); } catch (error) {
    if (error?.code !== "ESRCH") throw error;
  }
  await Promise.race([
    once(processHandle, "exit"),
    new Promise(resolve => setTimeout(resolve, 3_000)),
  ]);
  if (processHandle.exitCode === null) {
    try { process.kill(-processHandle.pid, "SIGKILL"); } catch (error) {
      if (error?.code !== "ESRCH") throw error;
    }
    await once(processHandle, "exit");
  }
});

test("RELAY-001 Worker rejects invalid credentials before WebSocket upgrade", async () => {
  const status = await requestUpgrade("/ws/runtime-test-device?role=dashboard&token=wrong");
  assert.equal(status, 401);
});

test("RELAY-011 Worker accepts Agent bearer token authentication", async () => {
  const status = await requestUpgrade(
    "/ws/bearer-auth-device?role=agent",
    { Authorization: `Bearer ${agentToken}` },
  );
  assert.equal(status, 101);
});

test("RELAY-012 Worker rejects an invalid Agent bearer token", async () => {
  const status = await requestUpgrade(
    "/ws/bearer-auth-invalid-device?role=agent",
    { Authorization: "Bearer wrong-token" },
  );
  assert.equal(status, 401);
});

test("BASE-002 Worker runtime authenticates both roles and routes messages through Durable Object", async () => {
  const agent = connect("agent", agentToken);
  const agentConnected = nextMessage(agent, value => value.type === "connected");
  await agentConnected;

  const dashboard = connect("dashboard", dashboardToken);
  const dashboardOnline = nextMessage(dashboard, value => value.type === "agent_status" && value.message === "online");
  await dashboardOnline;

  const forwarded = nextMessage(agent, value => value.type === "list_projects" && value.request_id === "runtime-projects-1");
  dashboard.send(JSON.stringify({ type: "list_projects", request_id: "runtime-projects-1" }));
  const message = await forwarded;
  assert.equal(message.request_id, "runtime-projects-1");

  agent.close();
  dashboard.close();
});


async function expectNoMatchingMessage(socket, predicate, duration = 250) {
  return new Promise(resolve => {
    const listener = event => {
      let value;
      try { value = JSON.parse(String(event.data)); } catch { return; }
      if (predicate(value)) {
        clearTimeout(timer);
        socket.removeEventListener("message", listener);
        resolve(false);
      }
    };
    const timer = setTimeout(() => {
      socket.removeEventListener("message", listener);
      resolve(true);
    }, duration);
    socket.addEventListener("message", listener);
  });
}

test("RELAY-004 Agent responses route only to the matching Dashboard device", async () => {
  const agentA = connect("agent", agentToken, "agent-response-a");
  await nextMessage(agentA, value => value.type === "connected");
  const agentB = connect("agent", agentToken, "agent-response-b");
  await nextMessage(agentB, value => value.type === "connected");
  const dashboardA = connect("dashboard", dashboardToken, "agent-response-a");
  await nextMessage(dashboardA, value => value.type === "agent_status" && value.message === "online");
  const dashboardB = connect("dashboard", dashboardToken, "agent-response-b");
  await nextMessage(dashboardB, value => value.type === "agent_status" && value.message === "online");

  const routed = nextMessage(
    dashboardA,
    value => value.type === "folder_list" && value.request_id === "agent-response-a-only",
  );
  agentA.send(JSON.stringify({
    type: "folder_list",
    request_id: "agent-response-a-only",
    folders: [],
  }));
  await routed;
  assert.equal(
    await expectNoMatchingMessage(
      dashboardB,
      value => value.request_id === "agent-response-a-only",
    ),
    true,
  );
  agentA.close();
  agentB.close();
  dashboardA.close();
  dashboardB.close();
});

test("RELAY-005 Agent cannot send Dashboard-only commands through the Relay", async () => {
  const agent = connect("agent", agentToken, "role-boundary-device");
  await nextMessage(agent, value => value.type === "connected");
  const dashboard = connect("dashboard", dashboardToken, "role-boundary-device");
  await nextMessage(dashboard, value => value.type === "agent_status" && value.message === "online");

  const rejected = nextMessage(agent, value => value.type === "error" && value.request_id === "agent-forbidden-command");
  agent.send(JSON.stringify({ type: "list_projects", request_id: "agent-forbidden-command" }));
  const error = await rejected;
  assert.match(error.message, /not permitted/i);
  assert.equal(
    await expectNoMatchingMessage(dashboard, value => value.request_id === "agent-forbidden-command"),
    true,
  );
  agent.close();
  dashboard.close();
});

test("RELAY-006 malformed JSON and unknown message types fail safely", async () => {
  const agent = connect("agent", agentToken, "malformed-message-device");
  await nextMessage(agent, value => value.type === "connected");
  const dashboard = connect("dashboard", dashboardToken, "malformed-message-device");
  await nextMessage(dashboard, value => value.type === "agent_status" && value.message === "online");

  const malformed = nextMessage(dashboard, value => value.type === "error" && /invalid message format/i.test(value.message));
  dashboard.send("{malformed-json");
  await malformed;
  const unknown = nextMessage(dashboard, value => value.type === "error" && /not permitted/i.test(value.message));
  dashboard.send(JSON.stringify({ type: "unknown_operation", request_id: "unknown-operation" }));
  await unknown;

  const stillRouted = nextMessage(
    agent,
    value => value.type === "list_projects" && value.request_id === "valid-after-invalid",
  );
  dashboard.send(JSON.stringify({ type: "list_projects", request_id: "valid-after-invalid" }));
  await stillRouted;
  agent.close();
  dashboard.close();
});

test("RELAY-007 Worker rejects oversized WebSocket messages before forwarding", async () => {
  const agent = connect("agent", agentToken, "oversized-message-device");
  await nextMessage(agent, value => value.type === "connected");
  const rejection = nextMessage(
    agent,
    value => value.type === "error" && /too large/i.test(value.message),
  );
  agent.send("x".repeat(48_001));
  const error = await rejection;
  assert.match(error.message, /48 KB/);
  agent.close();
});

test("RELAY-009 disconnecting one device does not interrupt unrelated sessions", async () => {
  const agentA = connect("agent", agentToken, "disconnect-isolation-a");
  await nextMessage(agentA, value => value.type === "connected");
  const dashboardA = connect("dashboard", dashboardToken, "disconnect-isolation-a");
  await nextMessage(dashboardA, value => value.type === "agent_status" && value.message === "online");
  const agentB = connect("agent", agentToken, "disconnect-isolation-b");
  await nextMessage(agentB, value => value.type === "connected");
  const dashboardB = connect("dashboard", dashboardToken, "disconnect-isolation-b");
  await nextMessage(dashboardB, value => value.type === "agent_status" && value.message === "online");

  dashboardA.close();
  const response = nextMessage(
    dashboardB,
    value => value.type === "folder_list" && value.request_id === "unrelated-device-still-live",
  );
  agentB.send(JSON.stringify({
    type: "folder_list",
    request_id: "unrelated-device-still-live",
    folders: [],
  }));
  await response;
  assert.equal(agentA.readyState, WebSocket.OPEN);
  assert.equal(dashboardB.readyState, WebSocket.OPEN);
  agentA.close();
  agentB.close();
  dashboardB.close();
});

test("RELAY-010 bridge URL and request ID helpers handle boundary inputs", () => {
  assert.equal(
    resolveWebSocketUrl("ws://localhost:8787", { protocol: "https:", hostname: "192.0.2.10" }),
    "wss://192.0.2.10:8787",
  );
  assert.equal(
    resolveWebSocketUrl("wss://relay.example.test", { protocol: "https:", hostname: "app.example.test" }),
    "wss://relay.example.test",
  );
  assert.equal(createRequestId({ randomUUID: () => "relay-boundary-id" }), "relay-boundary-id");
});


test("RELAY-002 connection role and device identity cannot be spoofed by message fields", async () => {
  const agentA = connect("agent", agentToken, "identity-bound-device-a");
  await nextMessage(agentA, value => value.type === "connected");
  const agentB = connect("agent", agentToken, "identity-bound-device-b");
  await nextMessage(agentB, value => value.type === "connected");
  const dashboardA = connect("dashboard", dashboardToken, "identity-bound-device-a");
  await nextMessage(dashboardA, value => value.type === "agent_status" && value.message === "online");
  const dashboardB = connect("dashboard", dashboardToken, "identity-bound-device-b");
  await nextMessage(dashboardB, value => value.type === "agent_status" && value.message === "online");

  const routed = nextMessage(
    dashboardA,
    value => value.type === "folder_list" && value.request_id === "spoofed-device-field",
  );
  agentA.send(JSON.stringify({
    type: "folder_list",
    request_id: "spoofed-device-field",
    device_id: "identity-bound-device-b",
    role: "dashboard",
    folders: [],
  }));
  await routed;
  assert.equal(
    await expectNoMatchingMessage(
      dashboardB,
      value => value.request_id === "spoofed-device-field",
    ),
    true,
  );
  agentA.close();
  agentB.close();
  dashboardA.close();
  dashboardB.close();
});


test("BASE-001 Dashboard requests and Agent responses complete a same-device Worker round trip", async () => {
  const agent = connect("agent", agentToken, "baseline-round-trip");
  await nextMessage(agent, value => value.type === "connected");
  const dashboard = connect("dashboard", dashboardToken, "baseline-round-trip");
  await nextMessage(dashboard, value => value.type === "agent_status" && value.message === "online");

  const request = nextMessage(
    agent,
    value => value.type === "list_projects" && value.request_id === "baseline-round-trip-request",
  );
  dashboard.send(JSON.stringify({ type: "list_projects", request_id: "baseline-round-trip-request" }));
  await request;
  const response = nextMessage(
    dashboard,
    value => value.type === "projects_list" && value.request_id === "baseline-round-trip-request",
  );
  agent.send(JSON.stringify({
    type: "projects_list",
    request_id: "baseline-round-trip-request",
    projects: [],
  }));
  await response;
  agent.close();
  dashboard.close();
});

test("BASE-007 LAN selection prefers active physical Wi-Fi and rejects inactive overrides", () => {
  const entries = [
    { name: "docker0", address: "172.17.0.1", physical: false, wireless: false },
    { name: "eth0", address: "192.0.2.20", physical: true, wireless: false },
    { name: "wlan0", address: "192.0.2.30", physical: true, wireless: true },
    { name: "wlan1", address: "192.0.2.31", physical: true, wireless: true, active: false },
  ];
  assert.deepEqual(
    selectLanAddresses(entries, { iface: "eth0", src: "192.0.2.20" }),
    ["192.0.2.30", "192.0.2.20"],
  );
  assert.throws(
    () => selectLanAddresses(entries, {}, "192.0.2.31"),
    /bukan alamat IPv4 aktif/,
  );
});


test("BASE-010 ESLint completes with zero warnings", () => {
  const output = execFileSync(
    "./node_modules/.bin/eslint",
    [".", "--max-warnings=0"],
    { encoding: "utf8", timeout: 120_000 },
  );
  assert.equal(output.trim(), "");
});
