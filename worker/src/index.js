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
  "audit_event",
]);

const REMOTE_AUDIT_RESPONSES = new Set([
  "audit_event",
  "process_started",
  "process_exit",
  "process_stopped",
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

  async recordAudit(event, fields = {}) {
    if (!this.state?.storage?.put) {
      if (this.env?.REQUIRE_ACCESS_IDENTITY === "true") {
        throw new Error("Remote audit storage is unavailable");
      }
      return;
    }
    const timestamp = Date.now();
    const record = {
      event,
      timestamp: new Date(timestamp).toISOString(),
      ...fields,
    };
    const key = `audit:${String(timestamp).padStart(13, "0")}:${crypto.randomUUID()}`;
    await this.state.storage.put(key, record);

    // Retain at least 90 days; cap storage at 10,000 newest records.
    if (this.state.storage.list && this.state.storage.delete) {
      const records = await this.state.storage.list({ prefix: "audit:", limit: 10_001 });
      const cutoff = timestamp - 90 * 24 * 60 * 60 * 1000;
      const expired = [];
      for (const [recordKey, value] of records) {
        const recordTime = Date.parse(value?.timestamp || "");
        if (!Number.isFinite(recordTime) || recordTime < cutoff) expired.push(recordKey);
      }
      const retained = [...records.keys()].filter((key) => !expired.includes(key));
      const overflow = retained.slice(0, Math.max(0, retained.length - 10_000));
      const remove = [...new Set([...expired, ...overflow])];
      if (remove.length) await this.state.storage.delete(remove);
    }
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

      // Never leave dashboard requests hanging or implicitly queue them while
      // the device Agent is offline. Status polling is handled above.
      if (role === "dashboard" && ![...this.sockets.values()].includes("agent")) {
        send(server, {
          type: "error",
          request_id: message.request_id,
          message: "Agent Offline. Operasi ditolak karena tidak ada Agent yang terhubung.",
        });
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
        try {
          await this.recordAudit("command_requested", {
            request_id: typeof message.request_id === "string" ? message.request_id : null,
            operation: message.type,
            operator_email: verifiedEmail || null,
            project: typeof message.project === "string" ? message.project.slice(0, 120) : null,
          });
        } catch {
          send(server, {
            type: "error",
            request_id: message.request_id,
            message: "Audit jarak jauh tidak tersedia. Operasi ditolak.",
          });
          return;
        }
      }

      if (role === "agent" && this.env?.REQUIRE_ACCESS_IDENTITY === "true" && REMOTE_AUDIT_RESPONSES.has(message.type)) {
        try {
          const event = message.type === "audit_event"
            ? String(message.event || "agent_audit_event").slice(0, 80)
            : `agent_${message.type}`;
          await this.recordAudit(event, {
            request_id: typeof message.request_id === "string" ? message.request_id : null,
            operator_email: typeof message.operator_email === "string" ? message.operator_email.slice(0, 320) : null,
            project: typeof message.project === "string" ? message.project.slice(0, 120) : null,
            operation: typeof message.operation === "string" ? message.operation.slice(0, 80) : null,
            approved: typeof message.approved === "boolean" ? message.approved : null,
            command_sha256: typeof message.command_sha256 === "string" ? message.command_sha256.slice(0, 64) : null,
            process_id: typeof message.process_id === "string" ? message.process_id.slice(0, 80) : null,
            exit_code: Number.isInteger(message.exit_code) ? message.exit_code : null,
            success: typeof message.success === "boolean" ? message.success : null,
            status: typeof message.status === "string" ? message.status.slice(0, 40) : null,
          });
        } catch {
          // The command request is durably recorded before it is forwarded.
          // Result-event persistence is retried by the Agent's local audit log.
        }
        if (message.type === "audit_event") return;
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
    if (clientIp !== "unknown") headers.set("X-NexBridge-Client-IP", clientIp);
    const roomRequest = new Request(request, { headers });

    console.log(`[NexBridge] WebSocket accepted: role=${role}, device=${match[1]}, access=${accessRequired ? "required" : "local-token"}`);
    const id = env.BRIDGE_ROOMS.idFromName(match[1]);
    return env.BRIDGE_ROOMS.get(id).fetch(roomRequest);
  },
};

export default worker;
