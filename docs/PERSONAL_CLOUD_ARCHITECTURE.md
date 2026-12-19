# Personal Cloud Architecture

NexBridge Personal keeps the user's projects and command execution on one trusted Ubuntu computer while moving the dashboard and relay control plane to Cloudflare.

## Target topology

```text
Browser / phone
    | HTTPS + Cloudflare Access
    v
Cloudflare Dashboard Worker (OpenNext)
    | WSS + browser Access session cookie
    v
Cloudflare Relay Worker + DeviceRoom Durable Object
    ^                 |
    | WSS outbound    | verified command + operator identity
    |                 v
Ubuntu Personal Agent ----> local project folders under ~/Downloads
    |
    +---- local TTY challenge approval
    |
    +---- systemd user-service sandbox for managed commands
```

The Ubuntu Agent initiates an outbound WSS connection to Cloudflare. No inbound port forwarding, public tunnel, or direct public access to the laptop is required. The Agent retains local project files, Git credentials, package caches, and process execution. Cloudflare stores the dashboard/control plane and the relay's bounded remote audit records; it does not receive project source files or command output by design.

## Trust boundaries

- The dashboard hostname is protected by its own hostname-based Cloudflare Access application and an Allow policy for the owner's identity.
- The relay hostname is protected by a separate hostname-based Access application. It needs a browser Allow policy and a Service Auth policy for the Agent's dedicated Access Service Token.
- The relay validates the browser identity against an exact email allowlist and binds the verified identity to forwarded commands.
- The Agent authenticates with both its dedicated bearer token and the relay Access Service Token. Both are stored only in the owner-only `agent/.env` file on Ubuntu.
- Every command still requires the local one-time TTY challenge. The browser's approval flag is not sufficient.
- The Agent accepts only the configured local project root. Project files are not uploaded to Cloudflare.
- The Agent-to-Cloudflare connection is outbound WSS; do not expose local ports 3001 or 8787 publicly.

## Cloudflare setup

1. Create or select a Cloudflare account and enable Workers.
2. Deploy the relay Worker from the GitHub Actions workflow after the production security gate is satisfied. It creates the `DeviceRoom` Durable Object binding/migration.
3. Attach a hostname to the relay Worker (a `workers.dev` hostname is acceptable). Create a hostname-based Access application for that exact hostname:
   - Allow the owner's exact identity for the browser.
   - Add a Service Auth policy for a dedicated Agent Access Service Token.
4. Create a separate hostname-based Access application for the dashboard Worker hostname, with an Allow policy restricted to the owner. Require MFA for the human identity.
5. Visit the relay hostname in the same browser that will open the dashboard and complete Access login. This primes the relay-host Access cookie used by the browser WebSocket.
6. Configure the GitHub `production` Environment secrets:
   - `CLOUDFLARE_API_TOKEN`, scoped to the target account and required Workers permissions.
   - `CLOUDFLARE_ACCOUNT_ID`.
   - `AGENT_TOKEN`, a long random secret unique to the Agent.
   - `NEXT_PUBLIC_BRIDGE_WS_URL`, exactly `wss://<relay-hostname>`.
   - `NEXT_PUBLIC_BRIDGE_DEVICE_ID`, matching the Ubuntu Agent device ID.
7. Configure the GitHub `production` Environment variables:
   - `NEXBRIDGE_RELAY_HOSTNAME` and `NEXBRIDGE_RELAY_ACCESS_READY=true`.
   - `NEXBRIDGE_DASHBOARD_HOSTNAME` and `NEXBRIDGE_DASHBOARD_ACCESS_READY=true`.
   - `NEXBRIDGE_ACCESS_ALLOWED_EMAILS`, the exact owner email allowlist.
   - `NEXBRIDGE_ACCESS_AGENT_SERVICE_TOKEN_ID`, the Service Token's exact Client ID.
8. Configure `agent/.env` on Ubuntu (never commit or paste these values):
   - `NEXBRIDGE_WS_URL=wss://<relay-hostname>`
   - `NEXBRIDGE_DEVICE_ID=<same-device-id-as-dashboard>`
   - `NEXBRIDGE_AGENT_TOKEN=<same-secret-as-GitHub-AGENT_TOKEN>`
   - `NEXBRIDGE_ACCESS_REQUIRED=true`
   - `NEXBRIDGE_ACCESS_CLIENT_ID=<Agent-Service-Token-Client-ID>`
   - `NEXBRIDGE_ACCESS_CLIENT_SECRET=<Agent-Service-Token-Client-Secret>`
9. Set `chmod 600 agent/.env`, then start the remote Agent with `npm run start:agent:remote` from the repository root. Keep the terminal open; command approval prompts are shown there.
10. Deploy the dashboard only after its Access hostname is ready. Use the same device ID and WSS relay URL configured for the Agent.

## Deploy workflow requirements

The `Deploy NexBridge to Cloudflare` workflow intentionally runs only from `main`, requires explicit production confirmation, and blocks both targets unless `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true`. It also checks relay and dashboard Access readiness before deploying the corresponding target. Do not bypass or remove these checks merely to make a deployment succeed.

The readiness attestation must remain unset until all release-gate items in [Cloudflare Deployment](CLOUDFLARE_DEPLOYMENT.md) have been independently completed, especially dedicated unprivileged Agent isolation or a restricted container/VM with explicitly shared project directories and network controls. The current same-UID systemd user-scope sandbox is a useful mitigation, not proof of complete host isolation.

## Local remote-Agent launcher

The new `npm run start:agent:remote` command is for the Personal topology. It:

- Requires a non-root interactive Linux user and an owner-only, non-symlink `agent/.env`.
- Requires a `wss://` relay origin, Agent token, Cloudflare Access Service Token, and `NEXBRIDGE_ACCESS_REQUIRED=true`.
- Installs the Agent's Python requirements in its local virtual environment.
- Starts only the Python Agent; it does not start a local Worker or Dashboard.
- Does not enable `NEXBRIDGE_DEV_MODE`; the Agent's normal sandbox preflight and local terminal approval remain enabled.

This launcher does not itself create Cloudflare resources, deploy Workers, create Access policies, or satisfy the production security gate.

## Personal-mode acceptance checks

- [ ] Dashboard is accessible only after Cloudflare Access authentication.
- [ ] Relay rejects unauthenticated browser and Agent connections.
- [ ] Agent Service Token ID is matched exactly; a human session cannot impersonate the Agent.
- [ ] Dashboard reports the correct single Ubuntu device online after the Agent connects over WSS.
- [ ] Project listing returns local project names; project source files remain on Ubuntu.
- [ ] A harmless read-only action works end to end.
- [ ] A command is rejected if the local TTY is unavailable or the challenge is not approved.
- [ ] A command runs only after the local challenge is approved, and Stop terminates its process group.
- [ ] Disconnecting the laptop takes the device offline; reconnecting restores the session without opening inbound ports.
- [ ] No token appears in browser URLs, logs, repository files, or command output.
- [ ] Dedicated Agent OS/container isolation and the remaining release gates are verified before production GO.
