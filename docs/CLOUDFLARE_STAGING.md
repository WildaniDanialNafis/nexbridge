# NexBridge Cloudflare Staging

This is the first online deployment path for the Personal architecture:

- Dashboard runs on Cloudflare Workers.
- Relay runs on a separate Cloudflare Worker with a SQLite Durable Object.
- The Python Agent and project files remain on the owner's Ubuntu computer.
- The Agent initiates an outbound WSS connection to the relay; no inbound port forwarding is needed.

Staging uses separate Worker names (`nexbridge-dashboard-staging` and `nexbridge-relay-staging`) and separate rate-limit namespaces. It does not overwrite the production Worker names. It always enables Cloudflare Access identity enforcement; there is no public-token fallback in this workflow.

## 1. Create a GitHub Environment

In GitHub, open **Settings → Environments** and create an environment named `staging`.

Add these environment secrets:

| Secret | Value |
|---|---|
| `CLOUDFLARE_API_TOKEN` | Cloudflare API token for the target account, with the required Workers deployment permissions |
| `CLOUDFLARE_ACCOUNT_ID` | Target Cloudflare account ID |
| `AGENT_TOKEN` | A dedicated random Agent bearer token; do not reuse a Dashboard or other application token |
| `NEXT_PUBLIC_BRIDGE_WS_URL` | Exact relay URL, `wss://nexbridge-relay-staging.<account-subdomain>.workers.dev` |
| `NEXT_PUBLIC_BRIDGE_DEVICE_ID` | Stable device ID, for example `ubuntu-main` |

Add these environment variables:

| Variable | Value |
|---|---|
| `NEXBRIDGE_STAGING_DASHBOARD_HOSTNAME` | `nexbridge-dashboard-staging.<account-subdomain>.workers.dev` |
| `NEXBRIDGE_STAGING_RELAY_HOSTNAME` | `nexbridge-relay-staging.<account-subdomain>.workers.dev` |
| `NEXBRIDGE_STAGING_ACCESS_ALLOWED_EMAILS` | Comma-separated exact email allowlist for the human operator |
| `NEXBRIDGE_STAGING_ACCESS_AGENT_SERVICE_TOKEN_ID` | Exact Client ID of the dedicated Agent Cloudflare Access Service Token |
| `NEXBRIDGE_STAGING_ACCESS_READY` | Set to `true` only after both Access applications and policies have been configured and tested |

Do not put secrets in repository files, workflow variables, URLs, or chat messages.

## 2. Configure hostname-based Cloudflare Access

Create two **Self-hosted / hostname-based** Access applications:

1. Dashboard hostname: allow only the owner's exact identity. Require MFA.
2. Relay hostname: add an Allow policy for the same owner identity and a separate Service Auth policy for the dedicated Agent Service Token.

Keep the applications scoped to the two staging hostnames. Do not create an Everyone/public policy. Do not use Worker-level Access policies for the WebSocket hostname; hostname-based Access is required for WebSocket upgrades.

Before setting `NEXBRIDGE_STAGING_ACCESS_READY=true`, verify:
- An unauthenticated private browser session cannot open the Dashboard.
- The owner can sign in and open the Dashboard.
- The relay hostname requires Access.
- The Agent Service Token is accepted by the relay Access policy.
- The relay hostname and `NEXT_PUBLIC_BRIDGE_WS_URL` match exactly.

## 3. Deploy staging

Open **Actions → Deploy NexBridge Staging to Cloudflare → Run workflow**.

Choose:
- `both` for the first deployment;
- `relay` or `dashboard` for a later individual update.

Set `confirm_staging=true`.

The workflow refuses to deploy unless all staging secrets and variables exist, the relay URL uses `wss://`, the operator allowlist is valid, and Access readiness is explicitly enabled. It changes the Worker names and rate-limit namespaces only in the temporary CI checkout before deployment. The production Worker names and production workflow are not changed.

## 4. Connect the Ubuntu Agent

Keep the Agent and projects on Ubuntu. Configure the Agent's owner-only `agent/.env` with the staging relay URL/device ID, the dedicated Agent bearer token, and the Cloudflare Access Service Token credentials. Use the variable names already documented by the Agent configuration:

- `NEXBRIDGE_ACCESS_REQUIRED=true`
- `NEXBRIDGE_ACCESS_CLIENT_ID`
- `NEXBRIDGE_ACCESS_CLIENT_SECRET`
- the Agent bearer-token setting used by the installed Agent version
- the staging relay WebSocket URL and device ID

Do not paste any of these secret values into GitHub issues, commits, logs, or ChatGPT.

Start the Agent using the repository's documented local development command. First confirm that the Dashboard reports the device online. Test only a harmless read-only action (for example, listing projects or reading Git status). The Agent still requires local owner TTY approval for command execution.

## 5. Boundaries

This is a staging deployment to make the cloud Dashboard and relay reachable behind Access. It is not a production security attestation. The current production workflow remains separately gated by `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true`; do not set that variable merely because staging works.

Staging does not move project source files to Cloudflare. It does not enable unattended remote command execution, bypass local approval, or make the Ubuntu Agent a cloud-hosted process. Keep staging data and credentials separate from production.
