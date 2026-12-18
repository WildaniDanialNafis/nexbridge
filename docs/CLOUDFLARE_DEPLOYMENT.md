# NexBridge Cloudflare Deployment

This guide covers two separate Cloudflare Workers:

- **Relay:** `nexbridge-relay`, a WebSocket Worker backed by the `DeviceRoom` SQLite Durable Object.
- **Dashboard:** `nexbridge-dashboard`, a Next.js application built with OpenNext for Cloudflare Workers.

The GitHub Actions workflows validate both targets. Production deployment is manual and uses the GitHub `production` Environment.

## Important security requirement

The dashboard can send Bash scripts to the Python Agent. Managed commands now use a systemd user-scope sandbox with a private user namespace, no-new-privileges, a read-only host filesystem, and writable access limited to the selected project and NexBridge cache. The Agent also requires a fresh local TTY challenge for every command execution or mutation; the dashboard's `approved` flag alone is never sufficient. This reduces risk but does not yet provide a dedicated Agent UID or prevent reads of other files accessible to the same Ubuntu account.

Production no longer embeds a Dashboard bearer token in browser JavaScript. The browser authenticates to the relay using its Cloudflare Access session cookie. Local LAN mode continues to use the separate Dashboard token from `worker/.dev.vars`. Do not expose either production hostname through an **unprotected** route. Hostname-based Cloudflare Access supports WebSocket connections; Worker-level Access policies do not. A `workers.dev` hostname is supported, so a custom domain is not required.

Both the dashboard and relay use their own **hostname-based Cloudflare Access applications**. Protect the dashboard hostname (for example, `nexbridge-dashboard.<account-subdomain>.workers.dev`) with an Allow policy restricted to your own identity. Protect the relay hostname (for example, `nexbridge-relay.<account-subdomain>.workers.dev`) with two policies: an Allow policy for your own browser identity and a Service Auth policy for the Agent's dedicated Cloudflare Access Service Token. Configure `NEXBRIDGE_ACCESS_AGENT_SERVICE_TOKEN_ID` with that token's exact Client ID; the Worker rejects human identities and all other service-token IDs for the Agent role. The relay Worker additionally verifies `ctx.access`, checks the browser email against `ACCESS_ALLOWED_EMAILS`, and stamps that verified email onto each dashboard command before forwarding it to the Agent. The Agent still requires its separate bearer token.

Do not use Worker-level Access policies for either WebSocket endpoint; Cloudflare documents that those policies reject WebSocket upgrades. Use hostname-based applications instead. The browser must first visit the relay hostname and complete Access login so its Access cookie is available to the dashboard's cross-host WebSocket connection. The Agent authenticates with Service Token headers and does not use an interactive login. A custom domain is not required; `workers.dev` hostnames are supported.

## 1. GitHub production Environment

In the repository, open **Settings → Environments → New environment** and create `production`. Configure required reviewers if available so a human must approve every production deployment.

Add these Environment **secrets**:

| Secret | Purpose |
|---|---|
| `CLOUDFLARE_API_TOKEN` | Cloudflare API token scoped to the target account and required Workers permissions |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account identifier |
| `AGENT_TOKEN` | Long random token used only by the Ubuntu Agent |
| `NEXT_PUBLIC_BRIDGE_WS_URL` | Relay WebSocket origin, for example `wss://nexbridge-relay.<account-subdomain>.workers.dev` |
| `NEXT_PUBLIC_BRIDGE_DEVICE_ID` | Stable device identifier, for example `ubuntu-main` |

Never reuse the Agent token as the Dashboard token. Never commit these values to Git.

Add these Environment **variables**:

| Variable | Purpose |
|---|---|
| `NEXBRIDGE_DASHBOARD_HOSTNAME` | Hostname attached to the dashboard Worker and protected by Access, without scheme or path |
| `NEXBRIDGE_DASHBOARD_ACCESS_READY` | Set to `true` only after the dashboard hostname and Access policy have been configured and independently tested |
| `NEXBRIDGE_RELAY_HOSTNAME` | Relay Worker hostname protected by hostname-based Access, without scheme or path |
| `NEXBRIDGE_RELAY_ACCESS_READY` | Set to `true` only after relay browser Allow and Agent Service Auth policies have been configured and tested |
| `NEXBRIDGE_ACCESS_ALLOWED_EMAILS` | Comma-separated exact email allowlist enforced by the relay Worker |
| `NEXBRIDGE_ACCESS_AGENT_SERVICE_TOKEN_ID` | Exact Client ID of the dedicated Agent Access Service Token; the Worker rejects other service tokens and human sessions attempting to use the Agent role |
| `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY` | Set to `true` only after every item in the security checklist below is implemented and verified |

The deployment workflow blocks both relay and dashboard deployment unless `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true`. It also requires relay Access readiness, a relay hostname, and an explicit email allowlist. Dashboard deployment additionally requires its own Access readiness variable and hostname.

## 2. Deploy the relay

Run **Actions → Deploy NexBridge to Cloudflare → Run workflow** and select `relay`. Confirm the production deployment checkbox.

The workflow deploys `worker/wrangler.toml`, writes `AGENT_TOKEN` as a Worker secret, and sets `REQUIRE_ACCESS_IDENTITY=true`, the exact `ACCESS_ALLOWED_EMAILS` allowlist, and `ACCESS_AGENT_SERVICE_TOKEN_ID` as Worker variables. The Durable Object migration is applied by `wrangler deploy`. A production Dashboard token is not deployed; browser identity is provided by Cloudflare Access.

The relay endpoint must use `wss://` and be protected by a hostname-based Access application. The Agent sends its role-specific token in an `Authorization: Bearer` header and its Cloudflare Access Service Token in `CF-Access-Client-Id` / `CF-Access-Client-Secret` headers; none are placed in the URL. The browser WebSocket automatically uses its Access session cookie for the relay hostname and no longer sends a Dashboard token in the URL. The Worker validates Access identity and the Agent bearer token before upgrading. Never log request query strings or publish any token.

The relay Worker uses a Cloudflare Rate Limiting binding to cap WebSocket connection attempts at 60 per minute per source IP and Cloudflare location. In Access mode, the Durable Object also limits command messages (package scripts, terminal/Bash, Git actions, stop and restart) to 10 per minute per verified operator email. The command limiter fails closed if its binding is missing or unavailable. Cloudflare documents these limits as approximate and eventually consistent, with separate counters per Cloudflare location rather than strict global limits. The dashboard Worker now applies an approximate 120-request-per-minute-per-source-IP/per-location HTTP limit to all dashboard HTTP traffic, including page and asset requests. It fails closed with 503 if the rate-limit binding or trusted `CF-Connecting-IP` value is unavailable. Like other Workers Rate Limiting bindings, the counter is approximate and per Cloudflare location, not a strict global quota; users behind the same NAT share an IP bucket.

## 3. Protect the dashboard (custom domain not required)

The simplest setup is to use the Worker's built-in `workers.dev` hostname. The expected hostname is `nexbridge-dashboard.<account-subdomain>.workers.dev`; obtain the account subdomain from Cloudflare Workers.

1. In Cloudflare Zero Trust, create a **Self-hosted / hostname-based Access application** for the exact dashboard hostname. Cloudflare supports hostname-based Access for `workers.dev` URLs.
2. Add an Allow policy restricted to your own identity (for example, your exact email address). Never use a public/Everyone allow policy.
3. Keep this application scoped to the dashboard hostname. The relay has its own hostname-based Access application and policies as described in the previous section; do not use Worker-level Access policies for either WebSocket endpoint.
4. Verify in a private browser session that an unauthenticated visitor is redirected to Access and cannot load the dashboard.
5. Sign in as the allowed identity and verify the dashboard loads only after Access authentication.
6. Confirm the dashboard's `workers.dev` hostname is covered by the Access application.
7. Only after these checks, set `NEXBRIDGE_DASHBOARD_ACCESS_READY=true` and `NEXBRIDGE_DASHBOARD_HOSTNAME` in the GitHub `production` Environment.

A custom domain can be used instead if you already have one, but it is not a prerequisite.

## 4. Complete the remote-access security checklist

The existing `docs/SECURITY.md` explicitly limits NexBridge to trusted LAN use until additional controls exist. Cloudflare Access is necessary but is **not sufficient** by itself. Do not set `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true` until all of these are complete:

- [ ] Hostname-based Cloudflare Access protects both dashboard and relay hostnames. The browser Allow policy is restricted to your identity and MFA; the relay also has a Service Auth policy for the Agent's dedicated Service Token. The relay Worker enforces the allowlisted email using `ctx.access.getIdentity()` and stamps it onto commands.
- [ ] Dashboard traffic uses HTTPS and the Agent-to-relay connection uses WSS. No HTTP/WS fallback or public tunnel bypass is enabled.
- [ ] The relay Worker requires an Access-authenticated request, validates the dashboard email against `ACCESS_ALLOWED_EMAILS`, and stamps the verified identity onto each command. The Agent records that identity in its audit log and displays it in the local TTY approval prompt. The Agent still requires a fresh host-terminal challenge; a dashboard-supplied approval flag alone cannot authorize execution.
- [x] Dashboard HTTP rate limiting is implemented in the custom OpenNext Worker entrypoint: 120 requests per minute per source IP and Cloudflare location, covering page, asset, and other HTTP requests. Missing binding/IP and limiter errors fail closed; over-limit requests receive 429. The relay Worker separately has an approximate 60-connection-attempts-per-minute-per-IP/per-location binding and a 10-command-per-minute-per-verified-operator binding in Access mode. Verify the deployed thresholds and account for shared-NAT users; these bindings are approximate and not strict global quotas.
- [x] The relay Durable Object now persists remote command requests before forwarding, host TTY approval outcomes from the Agent, and execution results/errors. Records include timestamp, verified Access operator email, request ID, operation and bounded outcome metadata; raw command/script contents and secrets are not stored. The Worker exposes no audit read/delete endpoint and retains up to 10,000 records for 90 days. This survives compromise of the Ubuntu Agent account, but a Cloudflare account administrator can still delete the Worker or Durable Object; it is remote retention, not cryptographic immutability. The Agent also keeps its local owner-only JSONL trail at `~/.local/state/nexbridge/audit.jsonl`.
- [ ] The Agent runs under a dedicated unprivileged Linux account or a restricted container/VM with explicitly shared project directories and network controls. The current systemd user-scope sandbox is a partial mitigation: it requires a non-root Agent, uses `PrivateUsers=yes`, `NoNewPrivileges=yes`, `ProtectSystem=strict`, and allows writes only to the project and cache, but it retains the same host UID and network access. It does not satisfy this release gate.
- [ ] Preview/deployment URLs and alternate routes cannot bypass the Access-protected dashboard hostname.

The relay now verifies Cloudflare Access identity and binds the verified email to each command. The local Agent audit trail and host-terminal approval remain safeguards, and the systemd sandbox is a partial OS-hardening step. Dedicated Agent isolation remains unimplemented. Remote audit events are persisted by the relay Durable Object, but the Cloudflare account administrator remains a trusted platform administrator. The GitHub deployment workflow deliberately requires an explicit security-readiness attestation before it will deploy either Worker.

Cloudflare Access is a perimeter control; it does not replace server-side command authorization or isolate Bash execution. The Agent-host TTY prompt still requires a person at the Ubuntu terminal, so unattended remote command execution is intentionally unavailable until a safer remote approval workflow replaces or supplements it. Use a dedicated unprivileged OS account and OS/container restrictions before treating this as a high-assurance remote administration system.

## 5. Deploy the dashboard

Run the workflow and select `dashboard` or `both`. Confirm the production deployment checkbox.

The workflow requires dashboard and relay Access readiness, validates the relay WebSocket origin uses `wss://`, and builds the dashboard with `NEXT_PUBLIC_BRIDGE_ACCESS_REQUIRED=true`. It does not embed a Dashboard bearer token in the production bundle.

If the hostname or Access configuration changes, set `NEXBRIDGE_DASHBOARD_ACCESS_READY` to anything other than `true` until the new configuration has been tested again. If any security control in the checklist changes or is disabled, also clear `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY`.

## 6. Smoke tests after deployment

Perform these checks manually after the workflow reports a successful deployment:

1. Open the dashboard hostname in a private browser session; verify Cloudflare Access authentication is required.
2. Open the relay hostname in the same browser and complete its hostname-based Access login. This primes the relay-host Access cookie used by the browser WebSocket.
3. Confirm the relay base URL displays its status message after Access authentication.
4. Configure the Agent's `NEXBRIDGE_ACCESS_REQUIRED=true`, `NEXBRIDGE_ACCESS_CLIENT_ID`, and `NEXBRIDGE_ACCESS_CLIENT_SECRET` in the owner-only `agent/.env`, alongside its Agent bearer token.
5. Start the NexBridge Python Agent on Ubuntu and confirm the dashboard reports it online.
6. Run only a harmless read-only action such as listing projects or checking Git status.
7. Confirm a non-allowed Access identity cannot reach the dashboard.
8. Confirm no Agent or Access Service Token appears in URLs, application logs, workflow output, or repository files. The browser no longer sends a Dashboard bearer token in its WebSocket URL.

Do not use destructive Bash commands as a deployment smoke test.

## 7. CI behavior

The repository uses Git's SHA-256 object format. The standard `actions/checkout` implementation initializes a SHA-1 object database and fails with `mismatched algorithms: client sha1; server sha256`. Both workflows therefore download the selected GitHub source tarball through the read-only GitHub API token instead of using `git checkout`. This does not change repository history or write to Git.

The `NexBridge CI` workflow runs for pull requests and pushes to `main`. It runs `npm run qa:local`, builds the OpenNext Cloudflare output, and performs Wrangler dry-run validation for both Workers. CI does not deploy production and does not need Cloudflare credentials.
