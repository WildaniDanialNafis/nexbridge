import { verifyCloudflareAccessJwt } from "./access.js";

const VERIFIED_OPERATOR_HEADER = "X-NexBridge-Verified-Operator";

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
    const operatorEmail = role === "dashboard"
      ? request.headers.get(VERIFIED_OPERATOR_HEADER)
      : null;

    // Replace a stale Agent session instead of rejecting the new one forever.
    // The dashboard observes the new Agent as online without an offline flap.
    if (role === "agent") {
      for (const [peer, peerInfo] of this.sockets) {
        if (peerInfo.role !== "agent") continue;
        this.sockets.delete(peer);
        try { peer.close(1012, "Agent session replaced by a newer connection"); } catch { /* stale socket */ }
      }
    }

    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    server.accept();
    this.sockets.set(server, { role, operatorEmail });

    const send = (peer, payload) => {
      try {
        peer.send(JSON.stringify(payload));
      } catch {
        this.sockets.delete(peer);
      }
    };

    if (role === "agent") {
      for (const [peer, peerInfo] of this.sockets) {
        if (peerInfo.role === "dashboard") send(peer, { type: "agent_status", message: "online" });
      }
      send(server, { type: "connected", role: "agent" });
    } else {
      const agentOnline = [...this.sockets.values()].some(info => info.role === "agent");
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
        const agentOnline = [...this.sockets.values()].some(info => info.role === "agent");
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

      // Never accept operator identity metadata from the browser. The Worker
      // overwrites it using the email claim from a verified Access JWT.
      let forwarded = raw;
      if (role === "dashboard") {
        const trustedMessage = { ...message };
        delete trustedMessage.operator_email;
        delete trustedMessage.operator_authentication;
        if (operatorEmail) {
          trustedMessage.operator_email = operatorEmail;
          trustedMessage.operator_authentication = "cloudflare_access";
        }
        forwarded = JSON.stringify(trustedMessage);
      }

      // Route dashboard commands only to the Agent. Route Agent output to dashboards.
      for (const [peer, peerInfo] of this.sockets) {
        if (peer === server) continue;
        const shouldForward = role === "dashboard"
          ? peerInfo.role === "agent"
          : peerInfo.role === "dashboard";
        if (!shouldForward) continue;
        try {
          peer.send(forwarded);
        } catch {
          this.sockets.delete(peer);
        }
      }
    });

    server.addEventListener("close", () => {
      const wasCurrentAgent = role === "agent" && this.sockets.get(server)?.role === "agent";
      this.sockets.delete(server);
      if (wasCurrentAgent && ![...this.sockets.values()].some(info => info.role === "agent")) {
        for (const [peer, peerInfo] of this.sockets) {
          if (peerInfo.role === "dashboard") send(peer, { type: "agent_status", message: "offline" });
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

    const role = url.searchParams.get("role");
    const authorization = request.headers.get("Authorization") ?? "";
    const bearer = authorization.match(/^Bearer ([^\s]+)$/i)?.[1] ?? "";
    const queryToken = url.searchParams.get("token") ?? "";
    // Agent credentials remain bearer-authenticated. Dashboard's shared token
    // is an additional device gate, not proof of the human operator's identity.
    const token = role === "agent" ? (bearer || queryToken) : role === "dashboard" ? queryToken : "";
    const expected = role === "agent" ? env.AGENT_TOKEN : role === "dashboard" ? env.DASHBOARD_TOKEN : "";
    if (!expected || token.length !== expected.length || token !== expected) {
      console.warn(`[NexBridge] WebSocket authentication rejected: role=${role || "missing"}, device=${match[1]}`);
      return new Response("Unauthorized", { status: 401 });
    }

    let operatorEmail = null;
    if (role === "dashboard") {
      const localHost = url.protocol === "http:" && ["localhost", "127.0.0.1", "::1"].includes(url.hostname);
      const localDevelopmentAllowed = env.ALLOW_LOCAL_DASHBOARD_AUTH === "true" && localHost;
      if (!localDevelopmentAllowed) {
        try {
          operatorEmail = await verifyCloudflareAccessJwt(
            request.headers.get("Cf-Access-Jwt-Assertion") ?? "",
            env,
          );
        } catch (error) {
          console.warn(`[NexBridge] Dashboard Access verification rejected: device=${match[1]}, reason=${error instanceof Error ? error.message : "invalid assertion"}`);
          return new Response("Cloudflare Access authentication required", { status: 401 });
        }
      }
    }

    // Strip any client-supplied internal identity header, then set it only after
    // successful JWT verification. The Durable Object uses this trusted value
    // to replace browser-supplied operator metadata before forwarding commands.
    const headers = new Headers(request.headers);
    headers.delete(VERIFIED_OPERATOR_HEADER);
    if (operatorEmail) headers.set(VERIFIED_OPERATOR_HEADER, operatorEmail);
    const trustedRequest = new Request(request, { headers });

    console.log(`[NexBridge] WebSocket accepted: role=${role}, device=${match[1]}`);
    const id = env.BRIDGE_ROOMS.idFromName(match[1]);
    return env.BRIDGE_ROOMS.get(id).fetch(trustedRequest);
  },
};

export default worker;
