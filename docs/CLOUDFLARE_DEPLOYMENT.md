# NexBridge Cloudflare Deployment

This guide covers two separate Cloudflare Workers:

- **Relay:** `nexbridge-relay`, a WebSocket Worker backed by the `DeviceRoom` SQLite Durable Object.
- **Dashboard:** `nexbridge-dashboard`, a Next.js application built with OpenNext for Cloudflare Workers.

The GitHub Actions workflows validate both targets. Production deployment is manual and uses the GitHub `production` Environment.

## Important security requirement

The dashboard can send Bash scripts to the Python Agent. Bash runs with the full permissions of the Ubuntu account running the Agent; the project working directory is not a sandbox.

The dashboard token is compiled into browser JavaScript as `NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN`. Treat it as a bearer credential, not as a server-only secret. Do not expose the dashboard through a public `workers.dev` URL.

The dashboard Wrangler config sets `workers_dev=false`. Before deploying it, attach a custom domain to the Worker and protect that hostname with Cloudflare Access (or a reviewed equivalent authentication layer). Keep the Access application and policy in place before enabling the GitHub readiness flag.

## 1. GitHub production Environment

In the repository, open **Settings → Environments → New environment** and create `production`. Configure required reviewers if available so a human must approve every production deployment.

Add these Environment **secrets**:

| Secret | Purpose |
|---|---|
| `CLOUDFLARE_API_TOKEN` | Cloudflare API token scoped to the target account and required Workers permissions |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account identifier |
| `AGENT_TOKEN` | Long random token used only by the Ubuntu Agent |
| `DASHBOARD_TOKEN` | Separate long random token used by the dashboard |
| `NEXT_PUBLIC_BRIDGE_WS_URL` | Relay WebSocket origin, for example `wss://nexbridge-relay.<account-subdomain>.workers.dev` |
| `NEXT_PUBLIC_BRIDGE_DEVICE_ID` | Stable device identifier, for example `ubuntu-main` |

Never reuse the Agent token as the Dashboard token. Never commit these values to Git.

Add these Environment **variables**:

| Variable | Purpose |
|---|---|
| `NEXBRIDGE_DASHBOARD_DOMAIN` | Hostname attached to the dashboard Worker and protected by Access, without scheme or path |
| `NEXBRIDGE_DASHBOARD_ACCESS_READY` | Set to the literal `true` only after the custom domain and Access policy have been configured and independently tested |

The dashboard workflow intentionally fails if the Access readiness variable or custom hostname is missing.

## 2. Deploy the relay

Run **Actions → Deploy NexBridge to Cloudflare → Run workflow** and select `relay`. Confirm the production deployment checkbox.

The workflow deploys `worker/wrangler.toml` and writes `AGENT_TOKEN` and `DASHBOARD_TOKEN` as Worker secrets. The Durable Object migration is applied by `wrangler deploy`.

The relay endpoint should use `wss://`. The Worker validates role-specific tokens before upgrading the WebSocket. Do not log or publish either token.

## 3. Protect and configure the dashboard domain

1. Choose a domain or subdomain in a Cloudflare-managed zone.
2. Attach the hostname as a custom domain to the `nexbridge-dashboard` Worker. Do not enable the `workers.dev` route.
3. In Cloudflare Zero Trust, create a Self-hosted Access application for that exact hostname.
4. Add an allow policy restricted to the intended user identity (for example, the owner's exact email identity). Do not use a public/Everyone allow policy.
5. Verify in a private browser session that an unauthenticated visitor is redirected to Access and cannot load the dashboard.
6. Sign in as the allowed identity and verify the dashboard loads only after Access authentication.
7. Confirm the dashboard custom hostname is the only dashboard route and that the Worker has no public `workers.dev` hostname.
8. Only after these checks, set `NEXBRIDGE_DASHBOARD_ACCESS_READY=true` in the GitHub `production` Environment.

Cloudflare Access is a perimeter control; it does not replace the dashboard's own authorization model or isolate Bash execution. Use a dedicated unprivileged OS account and OS/container restrictions for the Agent before treating this as a high-assurance remote administration system.

## 4. Deploy the dashboard

Run the workflow and select `dashboard` or `both`. Confirm the production deployment checkbox.

The workflow requires the Access readiness variable and hostname, validates the WebSocket origin uses `wss://`, and supplies the dashboard build-time configuration from Environment secrets. The dashboard deployment is blocked until the readiness gate passes.

If the domain or Access configuration changes, set `NEXBRIDGE_DASHBOARD_ACCESS_READY` to anything other than `true` until the new configuration has been tested again.

## 5. Smoke tests after deployment

Perform these checks manually after the workflow reports a successful deployment:

1. Open the dashboard custom domain in a private browser session; verify Cloudflare Access authentication is required.
2. Sign in with the allowed identity and confirm the dashboard loads.
3. Open the relay base URL; confirm it responds with the relay status message.
4. Start the NexBridge Python Agent on the Ubuntu laptop using its separately configured Agent token.
5. Confirm the dashboard reports the Agent online.
6. Run only a harmless read-only action such as listing projects or checking Git status.
7. Confirm a non-allowed Access identity cannot reach the dashboard.
8. Confirm no secrets appear in browser URLs, logs, workflow output, or repository files beyond the dashboard's intentionally browser-visible bearer token.

Do not use destructive Bash commands as a deployment smoke test.

## 6. CI behavior

The repository uses Git's SHA-256 object format. The standard `actions/checkout` implementation initializes a SHA-1 object database and fails with `mismatched algorithms: client sha1; server sha256`. Both workflows therefore download the selected GitHub source tarball through the read-only GitHub API token instead of using `git checkout`. This does not change repository history or write to Git.

The `NexBridge CI` workflow runs for pull requests and pushes to `main`. It runs `npm run qa:local`, builds the OpenNext Cloudflare output, and performs Wrangler dry-run validation for both Workers. CI does not deploy production and does not need Cloudflare credentials.
