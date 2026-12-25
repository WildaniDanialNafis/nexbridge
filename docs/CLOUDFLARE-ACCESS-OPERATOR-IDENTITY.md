# Cloudflare Access operator identity

NexBridge keeps two separate authentication layers:

- `AGENT_TOKEN` / `DASHBOARD_TOKEN` authenticate the device connection to the relay.
- Cloudflare Access authenticates the human using the Dashboard. The Worker verifies the Access JWT itself before accepting a Dashboard WebSocket.

The Dashboard token is still a shared device gate. It is not a user identity and must never be used as the operator email.

## 1. Configure Cloudflare Access

1. Give the deployed Worker a stable HTTPS custom hostname.
2. In Cloudflare Zero Trust, create a **Self-hosted** Access application for that hostname (cover the complete hostname, including the WebSocket path).
3. Add an allow policy for the intended operator email addresses or identity-provider groups. Do not use an Everyone/Bypass policy.
4. Copy the Access application's **Application Audience (AUD) Tag**.
5. Record the team domain, normally `https://<team-name>.cloudflareaccess.com`.

The Access application must protect the public Worker hostname. The Worker additionally verifies the signed `Cf-Access-Jwt-Assertion` header, issuer, audience, expiry, not-before time, signing key, subject, and email claim. A browser-supplied email or authentication flag is never accepted as identity.

## 2. Configure Worker secrets

Run from the repository root. Enter values only at the prompts; do not commit them or put them in `wrangler.toml`:

```bash
npx wrangler secret put CF_ACCESS_TEAM_DOMAIN --config worker/wrangler.toml
npx wrangler secret put CF_ACCESS_AUD --config worker/wrangler.toml
```

Ensure the existing `AGENT_TOKEN` and `DASHBOARD_TOKEN` Worker secrets are also present. Keep the Agent token configured in the Agent environment and the Dashboard token in the existing local Dashboard configuration. Never publish secret values.

Deploy the reviewed Worker after the PR is merged:

```bash
npx wrangler deploy --config worker/wrangler.toml
```

## 3. Local development

`npm run setup:lan` writes `ALLOW_LOCAL_DASHBOARD_AUTH=true` only to the ignored local `worker/.dev.vars`. The Worker honors this flag only when the request hostname is `localhost`, `127.0.0.1`, or `::1`. Local Dashboard sessions therefore have no verified operator email; local Broker approval remains unchanged.

Do not copy `ALLOW_LOCAL_DASHBOARD_AUTH` into Cloudflare Worker production variables or secrets. Non-loopback Dashboard connections fail closed unless a valid Cloudflare Access JWT is present.

## 4. Identity and approval behavior

For each Dashboard WebSocket, the Worker verifies the Access JWT and passes the verified email to the Durable Object through an internal request header. The Durable Object removes any `operator_email` and `operator_authentication` fields supplied by the browser, then inserts the verified identity before forwarding a command to Agent.

The Agent continues to require the existing local Owner Broker approval. Cloudflare Access identity is audit attribution; it does not approve a command, grant project access, or bypass the local approval gate.

If Access verification fails, the Dashboard WebSocket upgrade returns HTTP 401. Check the Access application hostname/policy, team domain, audience tag, and Worker secrets. Do not work around a failure by trusting a browser email field.

## 5. Security note

The existing `NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN` remains browser-visible and is sent as a WebSocket query parameter for compatibility. It is only an additional shared device gate; Cloudflare Access is the human identity boundary. Avoid sharing that token and plan a separate migration if the Dashboard transport is later changed to remove query-string credentials.
