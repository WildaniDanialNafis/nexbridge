# NexBridge Production Promotion

This runbook describes the guarded promotion path. It does not declare production ready by itself.

## One-time setup

### 1. GitHub Environment

Create a GitHub Actions Environment named `production` in repository settings.

Configure:
- Deployment branch restriction: `main` only.
- Required reviewers: the Product Owner (or another explicitly authorized reviewer).

Add these **Environment variables**:

| Name | Value |
|---|---|
| `NEXBRIDGE_PRODUCTION_DASHBOARD_HOSTNAME` | `nexbridge-dashboard.wildani25520010.workers.dev` |
| `NEXBRIDGE_PRODUCTION_RELAY_HOSTNAME` | `nexbridge-relay.wildani25520010.workers.dev` |
| `NEXBRIDGE_PRODUCTION_ACCESS_REQUIRED` | `true` |

Add these **Environment secrets**:

| Name | Purpose |
|---|---|
| `CLOUDFLARE_API_TOKEN` | Token scoped to the NexBridge Cloudflare account with the required Workers deployment and secret-write permissions |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID |
| `AGENT_TOKEN` | Unique production Agent bearer token (at least 32 characters) |
| `DASHBOARD_TOKEN` | Unique production Dashboard bearer token, different from the Agent token |
| `NEXT_PUBLIC_BRIDGE_WS_URL` | Exact production Relay URL, `wss://<production-relay-hostname>` |
| `NEXT_PUBLIC_BRIDGE_DEVICE_ID` | Production device ID, normally `ubuntu-main` |

The two production hostname variables must use the exact values shown above; the workflow rejects other hostnames. These values belong to the `production` Environment. Do not copy staging token values into production. The workflow reads secrets only after the production Environment approval gate.

### 2. Cloudflare Access

Create a hostname-based Cloudflare Access application for the **production Dashboard hostname** and require an authenticated identity (for example, an allow policy for the authorized email address or identity-provider group).

The workflow checks that an unauthenticated request to the Dashboard is redirected or denied before deployment and again after deployment.

Do not put the Relay behind an interactive Access login in this task. The Ubuntu Agent currently opens its WSS connection with its role-specific bearer token and does not send Cloudflare Access service-token headers. The Relay therefore remains reachable over WSS and authenticates Agent/Dashboard roles with distinct production bearer tokens. Protecting the Dashboard hostname does not require changing that Agent protocol.

Use hostname-based Access for any Worker hostname that needs WebSocket traffic. Cloudflare documents that Worker-level Access protection does not currently support WebSocket upgrade requests.

## Promotion procedure

1. Merge the reviewed promotion-pipeline PR to `main`.
2. Run **Deploy NexBridge Staging to Cloudflare** from `main`, selecting target `both` and confirming staging deployment.
3. Confirm the staging run completed successfully. Copy its numeric Actions run ID.
4. Run **Promote NexBridge Production** from `main`.
5. Supply the staging run ID and set `confirm_production=true`.
6. Approve the GitHub `production` Environment deployment when prompted.

The production workflow fails closed unless:
- It runs from `main` with explicit production confirmation.
- The supplied staging run is completed and successful, came from the staging deployment workflow on `main`, and has the exact same commit SHA as the promotion run.
- The staging preflight, Relay deployment, and Dashboard deployment jobs all succeeded.
- Production variables and secrets are present and valid.
- The production Dashboard is already protected by Cloudflare Access.
- Dashboard build and Wrangler startup inspection succeed.

The workflow downloads the source archive for the verified SHA, deploys the production Relay and Dashboard from that same source, then checks the Access gate and Relay health endpoint.

## Audit evidence

Each production workflow run records the source SHA, staging run ID, production run ID, deployment outcomes, and post-deployment checks in the GitHub Actions summary and uploads `nexbridge-production-promotion-evidence` for 90 days.

A failed or partially completed deployment remains a failed workflow run; its evidence artifact is retained when the artifact upload step can run. The two Worker deployments are separate Cloudflare operations and are not an atomic transaction.

## Scope and readiness

This pipeline is a controlled deployment mechanism, not a production-readiness certification. Broker–Executor integration, dedicated Linux UID isolation, immutable snapshots, and Ubuntu host security validation remain separate production blockers in `GOLDEN_BASELINE.md`.
