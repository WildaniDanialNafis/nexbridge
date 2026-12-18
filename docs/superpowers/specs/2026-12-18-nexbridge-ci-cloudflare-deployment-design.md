# NexBridge CI and Cloudflare Deployment — Design

Date: 2026-12-18

## Intent

Make NexBridge changes continuously testable and prepare a controlled Cloudflare release for both deployed components:
- `nexbridge-relay`: WebSocket relay backed by a SQLite Durable Object.
- `nexbridge-dashboard`: Next.js dashboard built and deployed with OpenNext Cloudflare.

The dashboard is a remote-control surface for an Ubuntu Agent. Successful deployment alone is not an acceptable release outcome; remote access must be protected.

## Goals

- Run existing project QA automatically for pull requests and pushes to `main`.
- Validate the OpenNext Cloudflare build and Wrangler dry-run builds for both Workers without production credentials.
- Provide a manually triggered production workflow with an explicit confirmation, GitHub Environment approval, secrets stored outside the repository, and a hard remote-access security readiness gate.
- Deploy the relay and dashboard as independently selectable targets.
- Publish the dashboard on its `workers.dev` hostname only behind a hostname-based Cloudflare Access application; a custom domain is optional. Block dashboard deployment until the Access policy is configured and verified.
- Document Cloudflare setup, required secrets/variables, and post-deployment smoke checks.

## Non-goals

- Changing the dashboard UI, Agent behavior, Bash execution semantics, or relay message protocol.
- Deploying production automatically on every push.
- Exposing the dashboard publicly without access protection.
- Committing Cloudflare tokens, Worker secrets, device credentials, or local environment files.

## Existing constraints

- `npm run qa:local` already runs install preflight, ESLint, Next.js build, bridge tests, Worker tests/TOML parsing, and Python Agent unit tests.
- Locked toolchain includes Next.js 16.5.3, OpenNext Cloudflare 1.21.1, and Wrangler 4.176.0.
- The relay uses a SQLite Durable Object migration (`new_sqlite_classes`); deploy it with `wrangler deploy`, not a versions-upload-only flow.
- The dashboard embeds `NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN` into browser JavaScript. It is a bearer credential, not a server-side secret.
- The Agent executes Bash using the Ubuntu account's full permissions. Project directory selection is not an OS sandbox.
- The security documentation currently restricts the prototype to trusted LAN use and prohibits public exposure without additional protections.

## Approaches considered

1. **CI only, manual deployment outside GitHub.** Lowest initial complexity, but repeats manual build/deploy steps and provides no consistent release gate.
2. **CI plus automatic production deployment on main.** Convenient, but unsafe while access controls and production configuration are not verified.
3. **CI plus manually triggered, environment-gated deployment (selected).** Provides repeatable tests, independent relay/dashboard deployment, GitHub Environment approvals, and an explicit dashboard Access readiness gate. This is the safest fit for the current prototype.

## Design

### Continuous integration

On pull requests to `main` and pushes to `main`:
1. Check out source.
2. Install Node.js 24 and Python 3.12.
3. Run `npm ci`.
4. Run `npm run qa:local`.
5. Build the OpenNext Cloudflare output.
6. Run Wrangler dry-run deployment validation for the dashboard and relay.
7. Do not use Cloudflare production credentials or modify Cloudflare resources.

### Production deployment

- Trigger only through `workflow_dispatch`.
- Require an explicit production confirmation.
- Use the GitHub `production` Environment so repository owners can require reviewer approval.
- Use `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` as environment secrets.
- Relay deployment sets `AGENT_TOKEN` and `DASHBOARD_TOKEN` as Worker secrets.
- Dashboard deployment requires `DASHBOARD_TOKEN`, `NEXT_PUBLIC_BRIDGE_WS_URL`, and `NEXT_PUBLIC_BRIDGE_DEVICE_ID`.
- Dashboard deployment is blocked unless the `NEXBRIDGE_DASHBOARD_ACCESS_READY=true` environment variable is configured.
- The dashboard Worker uses a `workers.dev` hostname protected by a hostname-based Cloudflare Access application. A custom domain is optional. The dashboard readiness variable must only be enabled after the Access policy is tested.
- The relay may use a `workers.dev` hostname because its WebSocket endpoint independently validates distinct Agent and Dashboard bearer tokens. It must not log those tokens.

### Release verification

- CI must pass before a PR is considered ready.
- After deployment, verify the relay health response, authenticated WebSocket handshake, Agent online status, dashboard access through the protected workers.dev or custom hostname, and one harmless read-only workspace operation.
- Never test remote command execution with destructive commands.
- Production deployment is not performed by this implementation task.

## Remaining operator inputs

The Cloudflare account, API token, dashboard hostname, Access policy, relay URL, device ID, and production secrets are account-specific and must be supplied/configured by the owner in Cloudflare and GitHub Environment settings. They must never be guessed or committed.
