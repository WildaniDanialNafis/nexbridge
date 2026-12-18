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

const COMMAND_REQUESTS = new Set([
  "run_script",
  "run_terminal_command",
  "run_shell_script",
  "git_action",
  "stop_process",
  "restart_process",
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
  socketIdentities = new Map();
  socketIps = new Map();

  constructor(state, env) {
    this.state = state;
    this.env = env;
  }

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
        this.socketIdentities.delete(peer);
        this.socketIps.delete(peer);
        try { peer.close(1012, "Agent session replaced by a newer connection"); } catch { /* stale socket */ }
      }
    }

    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    server.accept();
    this.sockets.set(server, role);
    const operatorEmail = role === "dashboard" ? request.headers.get("X-NexBridge-Access-Email") : null;
    if (operatorEmail) this.socketIdentities.set(server, operatorEmail);
    const clientIp = request.headers.get("X-NexBridge-Client-IP");
    if (clientIp) this.socketIps.set(server, clientIp);

    const send = (peer, payload) => {
      try {
        peer.send(JSON.stringify(payload));
      } catch {
        this.sockets.delete(peer);
        this.socketIdentities.delete(peer);
        this.socketIps.delete(peer);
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

    server.addEventListener("message", async (event) => {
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

      if (role === "dashboard" && COMMAND_REQUESTS.has(message.type)) {
        const verifiedEmail = this.socketIdentities.get(server);
        const clientIp = this.socketIps.get(server);
        const rateLimitKey = verifiedEmail ? `user:${verifiedEmail}` : `ip:${clientIp || "unknown"}`;
        if (this.env?.REQUIRE_ACCESS_IDENTITY === "true") {
          if (!this.env.DASHBOARD_COMMAND_LIMITER) {
            send(server, {
              type: "error",
              request_id: message.request_id,
              message: "Pembatasan perintah belum dikonfigurasi. Operasi ditolak.",
            });
            return;
          }
          try {
            const rateLimit = await this.env.DASHBOARD_COMMAND_LIMITER.limit({ key: rateLimitKey });
            if (!rateLimit.success) {
              send(server, {
                type: "error",
                request_id: message.request_id,
                message: "Batas perintah tercapai. Tunggu satu menit sebelum mencoba lagi.",
              });
              return;
            }
          } catch {
            send(server, {
              type: "error",
              request_id: message.request_id,
              message: "Pembatasan perintah tidak tersedia. Operasi ditolak.",
            });
            return;
          }
        }
      }

      // Route dashboard commands only to the Agent. Route Agent output to dashboards.
      for (const [peer, peerRole] of this.sockets) {
        if (peer === server) continue;
        const shouldForward = role === "dashboard" ? peerRole === "agent" : peerRole === "dashboard";
        if (!shouldForward) continue;
        try {
          if (role === "dashboard") {
            const forwarded = { ...message };
            delete forwarded.operator_email;
            delete forwarded.operator_authentication;
            const verifiedEmail = this.socketIdentities.get(server);
            if (verifiedEmail) {
              forwarded.operator_email = verifiedEmail;
              forwarded.operator_authentication = "cloudflare_access";
            }
            peer.send(JSON.stringify(forwarded));
          } else {
            peer.send(raw);
          }
        } catch {
          this.sockets.delete(peer);
          this.socketIdentities.delete(peer);
          this.socketIps.delete(peer);
        }
      }
    });

    server.addEventListener("close", () => {
      const wasCurrentAgent = role === "agent" && this.sockets.get(server) === "agent";
      this.sockets.delete(server);
      this.socketIdentities.delete(server);
      this.socketIps.delete(server);
      if (wasCurrentAgent && ![...this.sockets.values()].includes("agent")) {
        for (const [peer, peerRole] of this.sockets) {
          if (peerRole === "dashboard") send(peer, { type: "agent_status", message: "offline" });
        }
      }
    });

    server.addEventListener("error", () => {
      this.sockets.delete(server);
      this.socketIdentities.delete(server);
      this.socketIps.delete(server);
    });
    return new Response(null, { status: 101, webSocket: client });
  }
}

const worker = {
  async fetch(request, env, ctx) {
    const accessRequired = env.REQUIRE_ACCESS_IDENTITY === "true";
    if (accessRequired && !ctx?.access) {
      return new Response("Cloudflare Access authentication required", { status: 403 });
    }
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
    if (role !== "agent" && role !== "dashboard") {
      return new Response("Invalid role", { status: 400 });
    }

    let accessEmail = null;
    if (accessRequired) {
      let identity;
      try {
        identity = await ctx.access.getIdentity();
      } catch {
        return new Response("Cloudflare Access identity unavailable", { status: 403 });
      }
      if (role === "dashboard") {
        const email = typeof identity?.email === "string" ? identity.email.trim().toLowerCase() : "";
        const allowedEmails = new Set(
          String(env.ACCESS_ALLOWED_EMAILS || "")
            .split(",")
            .map((value) => value.trim().toLowerCase())
            .filter(Boolean),
        );
        if (identity?.service_token_status === true || !email || !allowedEmails.has(email)) {
          return new Response("Dashboard identity is not authorized", { status: 403 });
        }
        accessEmail = email;
      } else {
        const serviceTokenId = identity?.service_token_id || identity?.common_name || "";
        if (
          identity?.service_token_status !== true
          || !env.ACCESS_AGENT_SERVICE_TOKEN_ID
          || serviceTokenId !== env.ACCESS_AGENT_SERVICE_TOKEN_ID
        ) {
          return new Response("Agent Cloudflare Access Service Token is not authorized", { status: 403 });
        }
      }
    }

    // Agent credentials travel in Authorization, plus a Cloudflare Access
    // Service Token when hostname-based Access is enabled for this relay.
    const token = role === "agent"
      ? (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "")
      : accessRequired ? "" : (url.searchParams.get("token") ?? "");
    const expected = role === "agent" ? env.AGENT_TOKEN : accessRequired ? "" : env.DASHBOARD_TOKEN;
    if (role === "agent" && (!expected || token.length !== expected.length || token !== expected)) {
      console.warn(`[NexBridge] WebSocket authentication rejected: role=${role}, device=${match[1]}`);
      return new Response("Unauthorized", { status: 401 });
    }
    if (role === "dashboard" && !accessRequired && (!expected || token.length !== expected.length || token !== expected)) {
      console.warn(`[NexBridge] WebSocket authentication rejected: role=${role}, device=${match[1]}`);
      return new Response("Unauthorized", { status: 401 });
    }

    const headers = new Headers(request.headers);
    // Never trust identity headers supplied by a browser or Agent.
    headers.delete("x-nexbridge-access-email");
    headers.delete("x-nexbridge-client-ip");
    if (accessEmail) headers.set("X-NexBridge-Access-Email", accessEmail);
    const clientIp = request.headers.get("CF-Connecting-IP");
    if (clientIp) headers.set("X-NexBridge-Client-IP", clientIp);
    const roomRequest = new Request(request, { headers });

    console.log(`[NexBridge] WebSocket accepted: role=${role}, device=${match[1]}, access=${accessRequired ? "required" : "local-token"}`);
    const id = env.BRIDGE_ROOMS.idFromName(match[1]);
    return env.BRIDGE_ROOMS.get(id).fetch(roomRequest);
  },
};

export default worker;
