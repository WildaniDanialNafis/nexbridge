const DASHBOARD_REQUESTS = new Set([
  "get_status",
  "list_folders",
  "create_folder",
  "list_projects",
  "list_processes",
  "run_script",
  "stop_process",
  "restart_process",
  "git_status",
  "git_action",
  "run_terminal_command",
  "run_shell_script",
]);

const AGENT_RESPONSES = new Set([
  "folder_list",
  "folder_created",
  "projects_list",
  "processes_list",
  "process_started",
  "process_log",
  "process_exit",
  "process_stopped",
  "git_status",
  "git_result",
  "error",
]);

export class DeviceRoom {
  sockets = new Map();

  async fetch(request) {
    const url = new URL(request.url);
    if (request.headers.get("Upgrade") !== "websocket") {
      return new Response("WebSocket upgrade required", { status: 426 });
    }

    const role = url.searchParams.get("role");
    if (role !== "agent" && role !== "dashboard") {
      return new Response("Invalid role", { status: 400 });
    }

    // Replace a stale Agent session instead of rejecting the new one forever.
    // The dashboard observes the new Agent as online without an offline flap.
    if (role === "agent") {
      for (const [peer, peerRole] of this.sockets) {
        if (peerRole !== "agent") continue;
        this.sockets.delete(peer);
        try { peer.close(1012, "Agent session replaced by a newer connection"); } catch { /* stale socket */ }
      }
    }

    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    server.accept();
    this.sockets.set(server, role);

    const send = (peer, payload) => {
      try {
        peer.send(JSON.stringify(payload));
      } catch {
        this.sockets.delete(peer);
      }
    };

    if (role === "agent") {
      for (const [peer, peerRole] of this.sockets) {
        if (peerRole === "dashboard") send(peer, { type: "agent_status", message: "online" });
      }
      send(server, { type: "connected", role: "agent" });
    } else {
      const agentOnline = [...this.sockets.values()].includes("agent");
      send(server, { type: "agent_status", message: agentOnline ? "online" : "offline" });
    }

    server.addEventListener("message", (event) => {
      const raw = String(event.data);
      if (raw.length > 48_000) {
        send(server, { type: "error", message: "Message is too large. Maximum WebSocket message size is 48 KB." });
        return;
      }

      let message;
      try {
        message = JSON.parse(raw);
      } catch {
        send(server, { type: "error", message: "Invalid message format." });
        return;
      }

      if (role === "dashboard" && message?.type === "get_status") {
        const agentOnline = [...this.sockets.values()].includes("agent");
        send(server, {
          type: "agent_status",
          message: agentOnline ? "online" : "offline",
          request_id: message.request_id,
        });
        return;
      }

      const allowed = role === "dashboard" ? DASHBOARD_REQUESTS : AGENT_RESPONSES;
      if (!message || typeof message.type !== "string" || !allowed.has(message.type)) {
        send(server, { type: "error", request_id: message?.request_id, message: "Operation is not permitted." });
        return;
      }

      // Route dashboard commands only to the Agent. Route Agent output to dashboards.
      for (const [peer, peerRole] of this.sockets) {
        if (peer === server) continue;
        const shouldForward = role === "dashboard" ? peerRole === "agent" : peerRole === "dashboard";
        if (!shouldForward) continue;
        try {
          peer.send(raw);
        } catch {
          this.sockets.delete(peer);
        }
      }
    });

    server.addEventListener("close", () => {
      const wasCurrentAgent = role === "agent" && this.sockets.get(server) === "agent";
      this.sockets.delete(server);
      if (wasCurrentAgent && ![...this.sockets.values()].includes("agent")) {
        for (const [peer, peerRole] of this.sockets) {
          if (peerRole === "dashboard") send(peer, { type: "agent_status", message: "offline" });
        }
      }
    });

    server.addEventListener("error", () => this.sockets.delete(server));
    return new Response(null, { status: 101, webSocket: client });
  }
}

const worker = {
  async fetch(request, env) {
    const url = new URL(request.url);
    const match = url.pathname.match(/^\/ws\/([a-zA-Z0-9_-]{1,64})$/);
    if (!match) {
      return new Response("NexBridge relay is running. Connect via /ws/{deviceId}.", { status: 200 });
    }
    if (request.headers.get("Upgrade") !== "websocket") {
      return new Response("WebSocket upgrade required", { status: 426 });
    }

    if (!env.RELAY_CONNECTION_LIMITER) {
      return new Response("Relay rate limiting is not configured", { status: 503 });
    }
    const clientIp = request.headers.get("CF-Connecting-IP") || "unknown";
    const rateLimit = await env.RELAY_CONNECTION_LIMITER.limit({ key: clientIp });
    if (!rateLimit.success) {
      return new Response("Too Many Requests", { status: 429, headers: { "Retry-After": "60" } });
    }

    const role = url.searchParams.get("role");
    // Agent credentials travel in the Authorization header, never the URL.
    // Browser WebSocket clients cannot set custom headers, so the dashboard
    // currently retains its browser-compatible query-token transport.
    const token = role === "agent"
      ? (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "")
      : role === "dashboard" ? (url.searchParams.get("token") ?? "") : "";
    const expected = role === "agent" ? env.AGENT_TOKEN : role === "dashboard" ? env.DASHBOARD_TOKEN : "";
    if (!expected || token.length !== expected.length || token !== expected) {
      console.warn(`[NexBridge] WebSocket authentication rejected: role=${role || "missing"}, device=${match[1]}`);
      return new Response("Unauthorized", { status: 401 });
    }

    console.log(`[NexBridge] WebSocket accepted: role=${role}, device=${match[1]}`);
    const id = env.BRIDGE_ROOMS.idFromName(match[1]);
    return env.BRIDGE_ROOMS.get(id).fetch(request);
  },
};

export default worker;
