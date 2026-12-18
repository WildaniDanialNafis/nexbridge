import test from "node:test";
import assert from "node:assert/strict";

class MockSocket extends EventTarget {
  sent = [];
  readyState = 1;
  accepted = false;
  closed = false;
  accept() { this.accepted = true; }
  send(value) { this.sent.push(String(value)); }
  close(code = 1000, reason = "") {
    if (this.closed) return;
    this.closed = true;
    this.readyState = 3;
    const event = new Event("close");
    Object.defineProperties(event, { code: { value: code }, reason: { value: reason } });
    this.dispatchEvent(event);
  }
  async message(payload) {
    const event = new Event("message");
    Object.defineProperty(event, "data", { value: JSON.stringify(payload) });
    this.dispatchEvent(event);
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  decoded() { return this.sent.map((value) => JSON.parse(value)); }
}

class MockWebSocketPair {
  constructor() {
    this[0] = new MockSocket();
    this[1] = new MockSocket();
  }
}

function createStorage() {
  const records = new Map();
  return {
    records,
    async put(key, value) { records.set(key, structuredClone(value)); },
    async list({ prefix = "", limit = 1000 } = {}) {
      return new Map([...records.entries()].filter(([key]) => key.startsWith(prefix)).slice(0, limit));
    },
    async delete(keys) {
      for (const key of Array.isArray(keys) ? keys : [keys]) records.delete(key);
    },
  };
}

const OriginalResponse = globalThis.Response;
class MockResponse {
  constructor(body, init = {}) {
    this.body = body;
    this.status = init.status ?? 200;
    this.headers = new Headers(init.headers);
    this.webSocket = init.webSocket;
  }
}
globalThis.Response = MockResponse;
globalThis.WebSocketPair = MockWebSocketPair;
const { default: worker, DeviceRoom } = await import("../worker/src/index.js?worker-room-tests=1");

function upgrade(role, operatorEmail = null, clientIp = null) {
  const headers = { Upgrade: "websocket" };
  if (operatorEmail) headers["X-NexBridge-Access-Email"] = operatorEmail;
  if (clientIp) headers["X-NexBridge-Client-IP"] = clientIp;
  return new Request(`http://nexbridge.local/ws/ubuntu-main?role=${role}`, { headers });
}

async function connect(room, role, operatorEmail = null, clientIp = null) {
  const response = await room.fetch(upgrade(role, operatorEmail, clientIp));
  assert.equal(response.status, 101);
  return response;
}

test("dashboard receives online status when Agent is already connected", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  const dashboardResponse = await connect(room, "dashboard");
  const messages = dashboardResponse.webSocket === undefined ? [] : [];
  // The mock pair's client is returned from the response; server-side message
  // observations are checked by finding the connected dashboard peer in room.
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  assert.ok(dashboardServer);
  assert.ok(dashboardServer.decoded().some((item) => item.type === "agent_status" && item.message === "online"));
  assert.equal(messages.length, 0);
});

test("dashboard can explicitly re-check Agent status", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  dashboardServer.message({ type: "get_status", request_id: "status-1" });
  assert.ok(dashboardServer.decoded().some((item) => item.type === "agent_status" && item.message === "online" && item.request_id === "status-1"));
});

test("dashboard operations fail closed with an explicit error while Agent is offline", async () => {
  const room = new DeviceRoom();
  await connect(room, "dashboard");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");

  await dashboardServer.message({ type: "list_projects", request_id: "offline-read-1" });
  await dashboardServer.message({ type: "run_shell_script", request_id: "offline-command-1", script: "touch /tmp/should-not-run" });

  const errors = dashboardServer.decoded().filter((item) => item.type === "error");
  assert.equal(errors.length, 2);
  assert.ok(errors.some((item) => item.request_id === "offline-read-1" && /Agent Offline/.test(item.message)));
  assert.ok(errors.some((item) => item.request_id === "offline-command-1" && /Agent Offline/.test(item.message)));
  assert.equal([...room.sockets.values()].filter((role) => role === "agent").length, 0);
});

test("dashboard requests are forwarded to the Agent", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  dashboardServer.message({ type: "list_projects", request_id: "projects-1" });
  assert.ok(agentServer.decoded().some((item) => item.type === "list_projects" && item.request_id === "projects-1"));
});

test("DeviceRoom stamps the authenticated Access email over forged dashboard identity fields", async () => {
  const storage = createStorage();
  const room = new DeviceRoom({ storage }, {
    REQUIRE_ACCESS_IDENTITY: "true",
    DASHBOARD_COMMAND_LIMITER: { async limit() { return { success: true }; } },
  });
  await connect(room, "agent");
  await connect(room, "dashboard", "owner@example.com");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  await dashboardServer.message({
    type: "run_shell_script",
    request_id: "access-identity-1",
    operator_email: "attacker@example.com",
    operator_authentication: "forged",
    script: "printf safe",
  });
  const forwarded = agentServer.decoded().find((item) => item.request_id === "access-identity-1");
  assert.equal(forwarded.operator_email, "owner@example.com");
  assert.equal(forwarded.operator_authentication, "cloudflare_access");
});

test("DeviceRoom rate limits dashboard commands per verified operator", async () => {
  const keys = [];
  let calls = 0;
  const storage = createStorage();
  const room = new DeviceRoom({ storage }, {
    REQUIRE_ACCESS_IDENTITY: "true",
    DASHBOARD_COMMAND_LIMITER: {
      async limit({ key }) {
        keys.push(key);
        calls += 1;
        return { success: calls === 1 };
      },
    },
  });
  await connect(room, "agent");
  await connect(room, "dashboard", "owner@example.com", "203.0.113.10");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  await dashboardServer.message({ type: "run_shell_script", request_id: "command-allowed", script: "printf safe" });
  await dashboardServer.message({ type: "run_shell_script", request_id: "command-limited", script: "printf blocked" });
  assert.ok(agentServer.decoded().some((item) => item.request_id === "command-allowed"));
  assert.equal(agentServer.decoded().some((item) => item.request_id === "command-limited"), false);
  assert.ok(dashboardServer.decoded().some((item) => item.type === "error" && item.request_id === "command-limited"));
  assert.deepEqual(keys, ["user:owner@example.com", "user:owner@example.com"]);
});

test("Access-required DeviceRoom fails closed when command limiter binding is missing", async () => {
  const storage = createStorage();
  const room = new DeviceRoom({ storage }, { REQUIRE_ACCESS_IDENTITY: "true" });
  await connect(room, "agent");
  await connect(room, "dashboard", "owner@example.com");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  await dashboardServer.message({ type: "run_shell_script", request_id: "command-no-limiter", script: "printf blocked" });
  assert.equal(agentServer.decoded().some((item) => item.request_id === "command-no-limiter"), false);
  assert.ok(dashboardServer.decoded().some((item) => item.type === "error" && item.request_id === "command-no-limiter"));
});

test("Access command requests and host approval outcomes are persisted in Durable Object storage", async () => {
  const storage = createStorage();
  const room = new DeviceRoom({ storage }, {
    REQUIRE_ACCESS_IDENTITY: "true",
    DASHBOARD_COMMAND_LIMITER: { async limit() { return { success: true }; } },
  });
  await connect(room, "agent");
  await connect(room, "dashboard", "owner@example.com");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  await dashboardServer.message({
    type: "run_shell_script",
    request_id: "audit-remote-1",
    project: "nexbridge",
    script: "printf safe",
  });
  const requested = [...storage.records.values()].find((item) => item.event === "command_requested");
  assert.equal(requested.request_id, "audit-remote-1");
  assert.equal(requested.operator_email, "owner@example.com");
  assert.equal(requested.operation, "run_shell_script");
  assert.equal("script" in requested, false);
  await agentServer.message({
    type: "audit_event",
    event: "local_approval_result",
    request_id: "audit-remote-1",
    project: "nexbridge",
    operation: "Bash script",
    approved: true,
    command_sha256: "a".repeat(64),
    operator_email: "owner@example.com",
  });
  const approval = [...storage.records.values()].find((item) => item.event === "local_approval_result");
  assert.equal(approval.approved, true);
  assert.equal(approval.command_sha256, "a".repeat(64));
  assert.equal(approval.operator_email, "owner@example.com");
});

test("Access command requests fail closed when durable remote audit storage is unavailable", async () => {
  const room = new DeviceRoom({}, {
    REQUIRE_ACCESS_IDENTITY: "true",
    DASHBOARD_COMMAND_LIMITER: { async limit() { return { success: true }; } },
  });
  await connect(room, "agent");
  await connect(room, "dashboard", "owner@example.com");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  await dashboardServer.message({ type: "run_shell_script", request_id: "audit-unavailable", script: "printf blocked" });
  assert.equal(agentServer.decoded().some((item) => item.request_id === "audit-unavailable"), false);
  assert.ok(dashboardServer.decoded().some((item) => item.type === "error" && /Audit/.test(item.message)));
});

test("a replacement Agent supersedes a stale socket without rejecting the new one", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  const oldAgent = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  const secondResponse = await connect(room, "agent");
  assert.equal(secondResponse.status, 101);
  const agents = [...room.sockets.entries()].filter(([, role]) => role === "agent");
  assert.equal(agents.length, 1);
  assert.equal(oldAgent.closed, true);
});

test("Agent disconnect notifies dashboards only when the active Agent leaves", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "dashboard");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket) === "agent");
  agentServer.close(1000, "test shutdown");
  assert.ok(dashboardServer.decoded().some((item) => item.type === "agent_status" && item.message === "offline"));
});

test.after(() => {
  globalThis.Response = OriginalResponse;
});


function relayRequest(path, { role, token, upgrade = true, headers: extraHeaders = {} } = {}) {
  const url = new URL(path, "https://relay.example");
  if (role) url.searchParams.set("role", role);
  const headers = { ...(upgrade ? { Upgrade: "websocket" } : {}), ...extraHeaders };
  if (token && role === "agent") headers.Authorization = `Bearer ${token}`;
  if (token && role === "dashboard") url.searchParams.set("token", token);
  return new Request(url, { headers });
}

function relayEnvironment() {
  const routed = [];
  return {
    routed,
    env: {
      AGENT_TOKEN: "agent-secret",
      DASHBOARD_TOKEN: "dashboard-secret",
      REQUIRE_ACCESS_IDENTITY: "false",
      ACCESS_ALLOWED_EMAILS: "",
      ACCESS_AGENT_SERVICE_TOKEN_ID: "agent-service-token-id",
      RELAY_CONNECTION_LIMITER: {
        async limit() { return { success: true }; },
      },
      BRIDGE_ROOMS: {
        idFromName(deviceId) { return deviceId; },
        get(deviceId) {
          return {
            async fetch(request) {
              routed.push({ deviceId, url: request.url, headers: new Headers(request.headers) });
              return new Response(null, { status: 101 });
            },
          };
        },
      },
    },
  };
}

test("relay rate limits WebSocket connection attempts", async () => {
  const { env, routed } = relayEnvironment();
  env.RELAY_CONNECTION_LIMITER.limit = async () => ({ success: false });
  const response = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: "agent-secret" }),
    env,
  );
  assert.equal(response.status, 429);
  assert.equal(response.headers.get("Retry-After"), "60");
  assert.equal(routed.length, 0);
});

test("relay rejects a missing or invalid bearer token", async () => {
  const { env } = relayEnvironment();
  const missing = await worker.fetch(relayRequest("/ws/ubuntu-main", { role: "agent" }), env);
  const invalid = await worker.fetch(relayRequest("/ws/ubuntu-main", { role: "agent", token: "wrong" }), env);
  assert.equal(missing.status, 401);
  assert.equal(invalid.status, 401);
});

test("relay rejects an Agent token supplied only in the URL", async () => {
  const { env } = relayEnvironment();
  const url = new URL("/ws/ubuntu-main?role=agent&token=agent-secret", "https://relay.example");
  const response = await worker.fetch(new Request(url, { headers: { Upgrade: "websocket" } }), env);
  assert.equal(response.status, 401);
});

test("relay keeps Agent and Dashboard credentials separate", async () => {
  const { env } = relayEnvironment();
  const agentWithDashboardToken = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: env.DASHBOARD_TOKEN }),
    env,
  );
  const dashboardWithAgentToken = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "dashboard", token: env.AGENT_TOKEN }),
    env,
  );
  assert.equal(agentWithDashboardToken.status, 401);
  assert.equal(dashboardWithAgentToken.status, 401);
});

test("relay rejects unknown roles and non-WebSocket requests", async () => {
  const { env } = relayEnvironment();
  const unknownRole = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "admin", token: "dashboard-secret" }),
    env,
  );
  const noUpgrade = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: "agent-secret", upgrade: false }),
    env,
  );
  assert.equal(unknownRole.status, 400);
  assert.equal(noUpgrade.status, 426);
});

test("relay routes authenticated connections to the requested device room", async () => {
  const { env, routed } = relayEnvironment();
  const response = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: "agent-secret" }),
    env,
  );
  assert.equal(response.status, 101);
  assert.equal(routed.length, 1);
  assert.equal(routed[0].deviceId, "ubuntu-main");
  assert.equal(new URL(routed[0].url).searchParams.get("role"), "agent");
  assert.equal(new URL(routed[0].url).searchParams.has("token"), false);
});

test("hostname Access identity is mandatory when remote identity mode is enabled", async () => {
  const { env, routed } = relayEnvironment();
  env.REQUIRE_ACCESS_IDENTITY = "true";
  env.ACCESS_ALLOWED_EMAILS = "owner@example.com";
  const response = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "dashboard" }),
    env,
  );
  assert.equal(response.status, 403);
  assert.equal(routed.length, 0);
});

test("Access dashboard session is bound to an allowlisted email and browser headers cannot spoof it", async () => {
  const { env, routed } = relayEnvironment();
  env.REQUIRE_ACCESS_IDENTITY = "true";
  env.ACCESS_ALLOWED_EMAILS = "owner@example.com";
  const response = await worker.fetch(
    relayRequest("/ws/ubuntu-main", {
      role: "dashboard",
      headers: { "X-NexBridge-Access-Email": "attacker@example.com" },
    }),
    env,
    { access: { async getIdentity() { return { email: "OWNER@example.com" }; } } },
  );
  assert.equal(response.status, 101);
  assert.equal(routed[0].headers.get("x-nexbridge-access-email"), "owner@example.com");
});

test("Access dashboard rejects service-token identities", async () => {
  const { env, routed } = relayEnvironment();
  env.REQUIRE_ACCESS_IDENTITY = "true";
  env.ACCESS_ALLOWED_EMAILS = "owner@example.com";
  const response = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "dashboard" }),
    env,
    { access: { async getIdentity() { return { email: "owner@example.com", service_token_status: true }; } } },
  );
  assert.equal(response.status, 403);
  assert.equal(routed.length, 0);
});

test("Access dashboard rejects an authenticated but non-allowlisted identity", async () => {
  const { env, routed } = relayEnvironment();
  env.REQUIRE_ACCESS_IDENTITY = "true";
  env.ACCESS_ALLOWED_EMAILS = "owner@example.com";
  const response = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "dashboard" }),
    env,
    { access: { async getIdentity() { return { email: "other@example.com" }; } } },
  );
  assert.equal(response.status, 403);
  assert.equal(routed.length, 0);
});

test("Access Agent session requires Access service authentication and the separate Agent bearer token", async () => {
  const { env, routed } = relayEnvironment();
  env.REQUIRE_ACCESS_IDENTITY = "true";
  const noAccess = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: "agent-secret" }),
    env,
  );
  const valid = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: "agent-secret" }),
    env,
    { access: { async getIdentity() { return { service_token_status: true, service_token_id: "agent-service-token-id" }; } } },
  );
  assert.equal(noAccess.status, 403);
  assert.equal(valid.status, 101);
  assert.equal(routed.length, 1);
});

test("Access Agent role rejects a human identity and a different service token", async () => {
  const { env, routed } = relayEnvironment();
  env.REQUIRE_ACCESS_IDENTITY = "true";
  const human = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: "agent-secret" }),
    env,
    { access: { async getIdentity() { return { email: "owner@example.com" }; } } },
  );
  const wrongService = await worker.fetch(
    relayRequest("/ws/ubuntu-main", { role: "agent", token: "agent-secret" }),
    env,
    { access: { async getIdentity() { return { service_token_status: true, service_token_id: "other-token" }; } } },
  );
  assert.equal(human.status, 403);
  assert.equal(wrongService.status, 403);
  assert.equal(routed.length, 0);
});

test("local dashboard token mode strips untrusted identity headers", async () => {
  const { env, routed } = relayEnvironment();
  const response = await worker.fetch(
    relayRequest("/ws/ubuntu-main", {
      role: "dashboard",
      token: "dashboard-secret",
      headers: {
        "X-NexBridge-Access-Email": "attacker@example.com",
        "X-NexBridge-Client-IP": "198.51.100.99",
        "CF-Connecting-IP": "203.0.113.10",
      },
    }),
    env,
  );
  assert.equal(response.status, 101);
  assert.equal(routed[0].headers.has("x-nexbridge-access-email"), false);
  assert.equal(routed[0].headers.get("x-nexbridge-client-ip"), "203.0.113.10");
});

test("Access-required relay protects the status route as well as WebSockets", async () => {
  const { env } = relayEnvironment();
  env.REQUIRE_ACCESS_IDENTITY = "true";
  const denied = await worker.fetch(new Request("https://relay.example/"), env);
  const allowed = await worker.fetch(
    new Request("https://relay.example/"),
    env,
    { access: { async getIdentity() { return { email: "owner@example.com" }; } } },
  );
  assert.equal(denied.status, 403);
  assert.equal(allowed.status, 200);
});

test("relay status endpoint remains available without WebSocket authentication", async () => {
  const { env, routed } = relayEnvironment();
  const response = await worker.fetch(new Request("https://relay.example/"), env);
  assert.equal(response.status, 200);
  assert.match(response.body, /NexBridge relay is running/);
  assert.equal(routed.length, 0);
});
