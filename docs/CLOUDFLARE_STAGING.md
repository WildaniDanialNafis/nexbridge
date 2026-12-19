# NexBridge Cloudflare Staging

This is the first online deployment path for the Personal architecture:

- Dashboard runs on Cloudflare Workers.
- Relay runs on a separate Cloudflare Worker with a SQLite Durable Object.
- The Python Agent and project files remain on the owner's Ubuntu computer.
- The Agent initiates an outbound WSS connection to the relay; no inbound port forwarding is needed.
- Staging uses isolated Worker names and rate-limit namespaces. It does not overwrite production Workers.

## Authentication model for the Free plan

This staging path does not require Cloudflare Zero Trust, Cloudflare Access, a custom domain, or a payment card.

- The relay requires a dedicated `AGENT_TOKEN` for the Ubuntu Agent.
- The relay requires a different dedicated `DASHBOARD_TOKEN` for the browser Dashboard.
- The Dashboard asks the owner to enter the token at login. The token is held in page memory and is not embedded in the public JavaScript build.
- The relay validates the Dashboard token before allowing the WebSocket session. The Agent token remains separate and is sent as an Authorization bearer credential.
- Use long, random, unique staging tokens. Do not reuse production credentials.
- This is a private staging access mechanism, not a production identity provider or a production security attestation. Keep the Dashboard token private and rotate it if it may have been exposed.

The relay continues to enforce role-specific message allowlists and connection rate limiting. Command execution still depends on the Ubuntu Agent's local approval flow.

## 1. GitHub Environment

In GitHub, open **Settings → Environments → staging**.

Environment variables:

| Variable | Value |
|---|---|
| `NEXBRIDGE_STAGING_DASHBOARD_HOSTNAME` | `nexbridge-dashboard-staging.wildani25520010.workers.dev` |
| `NEXBRIDGE_STAGING_RELAY_HOSTNAME` | `nexbridge-relay-staging.wildani25520010.workers.dev` |

Environment secrets:

| Secret | Value |
|---|---|
| `CLOUDFLARE_API_TOKEN` | Cloudflare API token scoped to this account with Workers Scripts edit and required Workers deployment permissions |
| `CLOUDFLARE_ACCOUNT_ID` | Target Cloudflare account ID |
| `AGENT_TOKEN` | Unique random Agent bearer token, at least 32 characters |
| `DASHBOARD_TOKEN` | Different unique random Dashboard bearer token, at least 32 characters |
| `NEXT_PUBLIC_BRIDGE_WS_URL` | `wss://nexbridge-relay-staging.wildani25520010.workers.dev` |
| `NEXT_PUBLIC_BRIDGE_DEVICE_ID` | Stable device ID, for example `ubuntu-main` |

Generate separate tokens locally on Ubuntu; never paste them into chat, issues, commits, terminal screenshots, or logs:

```bash
openssl rand -hex 32
openssl rand -hex 32
```

Copy the first output into `AGENT_TOKEN` and the second into `DASHBOARD_TOKEN`. Store them in a password manager. The workflow validates that both are at least 32 characters and different.

The previous Access-related variables (`NEXBRIDGE_STAGING_ACCESS_READY`, `NEXBRIDGE_STAGING_ACCESS_ALLOWED_EMAILS`, and `NEXBRIDGE_STAGING_ACCESS_AGENT_SERVICE_TOKEN_ID`) are not used by this token-authenticated staging workflow. They can remain unused; do not set an Access readiness flag.

## 2. Prepare the two staging Workers and a scoped API token

For least privilege, create the two Worker names once in the Cloudflare dashboard before using GitHub Actions:

1. Open **Workers & Pages → Create → Worker**.
2. Create a simple placeholder Worker named `nexbridge-relay-staging`.
3. Repeat for `nexbridge-dashboard-staging`.
4. Confirm both appear under Workers & Pages. The first GitHub deployment will replace their code with the NexBridge build.

Then open **My Profile → API Tokens → Create Token** (or the account-owned API token area if your account uses that interface). Create a token with the **Workers Editor** role scoped to only these two existing Workers. Cloudflare's current granular permissions require product-level Workers Admin to create new Workers; pre-creating the two placeholders allows the deployment token to use the narrower per-Worker Editor scope. Do not use the Global API Key.

Save the token directly as the GitHub Environment secret `CLOUDFLARE_API_TOKEN`. Do not paste it into ChatGPT or repository files.

## 3. Deploy staging

Before deployment, confirm the GitHub Actions CI checks are green and the required GitHub Environment values and secrets exist.

Open **Actions → Deploy NexBridge Staging to Cloudflare → Run workflow**.

Choose:
- `both` for the first deployment;
- `relay` or `dashboard` for a later individual update.

Set `confirm_staging=true`.

The workflow downloads the selected branch commit, changes only the temporary CI checkout to staging Worker names and isolated rate-limit namespaces, deploys the Relay with the two separate Worker secrets, then builds and deploys the Dashboard. Production Worker names and production workflow gates remain unchanged.

Expected hostnames:

- Dashboard: `https://nexbridge-dashboard-staging.wildani25520010.workers.dev`
- Relay health endpoint: `https://nexbridge-relay-staging.wildani25520010.workers.dev`

The Relay root health response should explain that WebSocket clients connect through `/ws/{deviceId}`.

## 4. Configure and start the Ubuntu Agent

Keep the Agent and project sources on Ubuntu. Configure the local Agent environment with:

- `NEXBRIDGE_WS_URL=wss://nexbridge-relay-staging.wildani25520010.workers.dev`
- `NEXBRIDGE_DEVICE_ID=ubuntu-main`
- `NEXBRIDGE_AGENT_TOKEN` set to the exact value stored in GitHub's `AGENT_TOKEN` secret.
- `NEXBRIDGE_ACCESS_REQUIRED=false` for this staging token-authenticated path.

Keep the environment file owner-only (mode `0600`). Never commit it or paste its contents into chat.

Start the Agent using the repository's documented local development command. Open the Dashboard hostname, enter the separate `DASHBOARD_TOKEN`, and confirm the device reports online. Test only harmless read-only operations first, such as listing projects or reading Git status.

The Agent and project files stay on Ubuntu. Remote command execution must continue to require local owner approval.

## 5. Boundaries

This is a staging deployment for validating the cloud Dashboard-to-local-Agent connection. It is not a production security attestation. Do not set `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY=true` merely because staging works.

Staging does not move project source files to Cloudflare, enable unattended remote execution, bypass local approval, or change the production deployment gate. Keep staging data and credentials separate from production.
