# NexBridge v0.1.1 — Mobile LAN Fix

## Fixed
- Replaced the assumption that `crypto.randomUUID()` is always available with a request-ID fallback for non-secure HTTP LAN browser contexts.
- Resolve loopback relay hostnames (`localhost`, `127.0.0.1`, `::1`) against the hostname from which the dashboard was opened. A phone now connects to the laptop's LAN hostname rather than its own loopback interface.
- Upgrade `ws://` to `wss://` when the dashboard itself is served over HTTPS.
- Added a 7-second relay/agent handshake timeout and clearer error feedback to prevent an endless-looking Connecting state.
- Clear the folder view when the agent reports offline, rather than showing stale folder data.

## Preserved
- Next.js App Router + TypeScript dashboard.
- Cloudflare Worker + Durable Object relay.
- Python agent and strict `~/Downloads` allowlist.
- Only `list_folders` and `create_folder` are accepted by the agent.

## Verification targets
- `npm run lint`
- `npm run build`
- `python3 -m unittest discover -s agent/tests -v`

This archive does not claim that physical mobile end-to-end testing or Cloudflare account deployment has been performed in the packaging environment.
