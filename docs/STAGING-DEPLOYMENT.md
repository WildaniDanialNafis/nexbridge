# NexBridge Staging Deployment

Staging is an isolated Cloudflare deployment. It does not promote or overwrite production.

## Resources

- Dashboard: https://nexbridge-dashboard-staging.wildani25520010.workers.dev
- Relay: wss://nexbridge-relay-staging.wildani25520010.workers.dev

The staging Workers have distinct names and a distinct Durable Objects namespace from production:
- `nexbridge-dashboard-staging`
- `nexbridge-relay-staging`

## GitHub Environment

Create or use the repository Environment named `staging`. Configure these Environment **secrets** there; do not put their values in the repository, workflow YAML, or PR:

| Secret | Purpose |
|---|---|
| `CLOUDFLARE_API_TOKEN` | Cloudflare deployment and Worker secret management |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account |
| `AGENT_TOKEN` | Staging Agent authentication |
| `DASHBOARD_TOKEN` | Staging Dashboard and Relay authentication |
| `NEXT_PUBLIC_BRIDGE_WS_URL` | Must equal `wss://nexbridge-relay-staging.wildani25520010.workers.dev` |
| `NEXT_PUBLIC_BRIDGE_DEVICE_ID` | Staging device identifier |

Use independent staging Agent and Dashboard tokens. Do not reuse production credentials. The workflow validates presence, minimum token lengths, token separation, and the staging Relay URL before any deployment. It does not print secret values.

## Deploy

After this workflow has been merged to `main`:

1. Open **Actions → Deploy NexBridge Staging → Run workflow**.
2. Select `main`.
3. Enter the exact full Git commit SHA to deploy (40 characters for SHA-1 or 64 for SHA-256), such as the reviewed head SHA of the intended PR.
4. Set `confirm_staging` to true.
5. Review the run and its `nexbridge-staging-deployment-evidence` artifact.

The workflow downloads that exact commit, runs the complete `npm run qa:local` suite, deploys the staging Relay and Dashboard, configures Relay secrets, and checks both public endpoints. It runs only from `main` and uses the GitHub Environment `staging`.

## Safety boundary

- This workflow never targets production Worker names or the `production` GitHub Environment.
- Staging must use staging-specific credentials and device identity.
- A successful HTTP health check proves deployment reachability, not full Agent/Executor functional acceptance.
- The Ubuntu Agent, Owner Broker, Project Store, and Executor still require their own host installation and functional acceptance before production use.
