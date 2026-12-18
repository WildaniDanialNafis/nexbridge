# NexBridge v0.3.3 — Connection Recovery Hotfix

## Why this release exists

The v0.3.2 dashboard could remain without a populated project/folder list if the one-time Agent status push was missed or if a stale Agent socket remained registered in the local Durable Object room. The page also relied on the first status push to request the initial workspace data.

## Fixes

- Added the `get_status` dashboard-to-Worker request and an explicit `agent_status` response.
- Dashboard requests status immediately after WebSocket open and polls every three seconds while connected.
- Project, process, and folder lists are loaded on the offline-to-online state transition.
- Worker replaces an existing stale Agent socket when a new authenticated Agent session connects.
- Worker logs WebSocket authentication rejection with role and device ID, never with the token.
- Agent retries rejected WebSocket sessions and prints a safe hint to check token/device configuration.
- LAN launcher clears the Next.js `.next` cache before startup so current `NEXT_PUBLIC_*` configuration is rebuilt.
- Added Worker room tests for initial status, explicit status refresh, message forwarding, Agent replacement, and disconnect notification.

## Preserved features

All v0.3.2 features remain: Project Manager, Script Explorer, Process Manager, Git Manager, and pasted multi-line Bash Command Console.

## Limitations

This release has passed automated tests and production build in the build environment. End-to-end testing on the user's Ubuntu laptop and phone must still be performed. The application remains intended for a trusted private LAN; the Bash console is not an OS sandbox and is not a public-internet deployment.
