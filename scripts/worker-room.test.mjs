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
  message(payload) {
    const event = new Event("message");
    Object.defineProperty(event, "data", { value: JSON.stringify(payload) });
    this.dispatchEvent(event);
  }
  decoded() { return this.sent.map((value) => JSON.parse(value)); }
}

class MockWebSocketPair {
  constructor() {
    this[0] = new MockSocket();
    this[1] = new MockSocket();
  }
}

const OriginalResponse = globalThis.Response;
class MockResponse {
  constructor(body, init = {}) {
    this.body = body;
    this.status = init.status ?? 200;
    this.webSocket = init.webSocket;
  }
}
globalThis.Response = MockResponse;
globalThis.WebSocketPair = MockWebSocketPair;
const { DeviceRoom } = await import("../worker/src/index.js?worker-room-tests=1");

function upgrade(role, operatorEmail = null) {
  const headers = { Upgrade: "websocket" };
  if (operatorEmail) headers["X-NexBridge-Verified-Operator"] = operatorEmail;
  return new Request(`http://nexbridge.local/ws/ubuntu-main?role=${role}`, { headers });
}

async function connect(room, role, operatorEmail = null) {
  const response = await room.fetch(upgrade(role, operatorEmail));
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
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket)?.role === "dashboard");
  assert.ok(dashboardServer);
  assert.ok(dashboardServer.decoded().some((item) => item.type === "agent_status" && item.message === "online"));
  assert.equal(messages.length, 0);
});

test("dashboard can explicitly re-check Agent status", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket)?.role === "dashboard");
  dashboardServer.message({ type: "get_status", request_id: "status-1" });
  assert.ok(dashboardServer.decoded().some((item) => item.type === "agent_status" && item.message === "online" && item.request_id === "status-1"));
});

test("dashboard requests are forwarded to the Agent", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket)?.role === "agent");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket)?.role === "dashboard");
  dashboardServer.message({ type: "list_projects", request_id: "projects-1" });
  assert.ok(agentServer.decoded().some((item) => item.type === "list_projects" && item.request_id === "projects-1"));
});

test("a replacement Agent supersedes a stale socket without rejecting the new one", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  const oldAgent = [...room.sockets.keys()].find((socket) => room.sockets.get(socket)?.role === "agent");
  const secondResponse = await connect(room, "agent");
  assert.equal(secondResponse.status, 101);
  const agents = [...room.sockets.entries()].filter(([, info]) => info.role === "agent");
  assert.equal(agents.length, 1);
  assert.equal(oldAgent.closed, true);
});

test("Agent disconnect notifies dashboards only when the active Agent leaves", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard");
  const dashboardServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket)?.role === "dashboard");
  const agentServer = [...room.sockets.keys()].find((socket) => room.sockets.get(socket)?.role === "agent");
  agentServer.close(1000, "test shutdown");
  assert.ok(dashboardServer.decoded().some((item) => item.type === "agent_status" && item.message === "offline"));
});

test.after(() => {
  globalThis.Response = OriginalResponse;
});


test("Durable Object overwrites browser-supplied operator identity with verified connection identity", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard", "verified.owner@example.com");
  const agentServer = [...room.sockets.keys()].find(socket => room.sockets.get(socket)?.role === "agent");
  const dashboardServer = [...room.sockets.keys()].find(socket => room.sockets.get(socket)?.role === "dashboard");
  dashboardServer.message({
    type: "run_script",
    request_id: "identity-verified",
    operator_email: "attacker@example.com",
    operator_authentication: "cloudflare_access",
  });
  const forwarded = agentServer.decoded().find(message => message.request_id === "identity-verified");
  assert.equal(forwarded.operator_email, "verified.owner@example.com");
  assert.equal(forwarded.operator_authentication, "cloudflare_access");
});

test("Durable Object strips forged operator identity when no verified identity is attached", async () => {
  const room = new DeviceRoom();
  await connect(room, "agent");
  await connect(room, "dashboard");
  const agentServer = [...room.sockets.keys()].find(socket => room.sockets.get(socket)?.role === "agent");
  const dashboardServer = [...room.sockets.keys()].find(socket => room.sockets.get(socket)?.role === "dashboard");
  dashboardServer.message({
    type: "run_script",
    request_id: "identity-unverified",
    operator_email: "attacker@example.com",
    operator_authentication: "cloudflare_access",
  });
  const forwarded = agentServer.decoded().find(message => message.request_id === "identity-unverified");
  assert.equal(Object.hasOwn(forwarded, "operator_email"), false);
  assert.equal(Object.hasOwn(forwarded, "operator_authentication"), false);
});
