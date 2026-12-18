# Implementation notes — NexBridge v0.3.4

## Operating mode

NexBridge is a local/LAN prototype. Next.js serves the dashboard on port 3001, the local Cloudflare Worker/Durable Object relay on port 8787, and the Python Agent maintains an outbound WebSocket. `npm run start:lan` supervises all three components.

## Supported operations

- Folder list/create under `~/Downloads`.
- Project discovery from immediate child directories containing `package.json`.
- Package script exploration and managed start/stop/restart.
- Git status, remote inspection, fetch, fast-forward-only pull, stage all, commit, push and branch switch.
- Bash Paste Console: multi-line Bash blocks, chaining, pipes, redirects, variables, loops and heredocs; stdout/stderr streaming; managed lifecycle.

## Bash runtime notes

The Bash Paste Console invokes `/bin/bash --noprofile --norc -c` with the selected project's directory as the initial cwd, `stdin=DEVNULL`, combined stdout/stderr pipe, and a new process session. It does not allocate a PTY. Interactive commands and prompts are therefore out of scope for v0.3.2. The shell runs with normal Ubuntu user permissions; there is no OS sandbox.

## Git authentication

NexBridge does not store GitHub credentials. Git inherits the Ubuntu user's Git configuration, credential helper and SSH agent environment. Interactive Git prompts are disabled to prevent a process from hanging without a terminal. Configure SSH keys/agent or a Git credential helper in the Ubuntu account before remote operations.

## Deployment boundary

The supported workflow is LAN testing only. Browser-visible dashboard bearer token and plain HTTP/WebSocket transport are not suitable for public deployment. Before Internet access, add real authentication, short-lived sessions, TLS-only transport, device revocation, server-side approvals, rate limits, persistent audit, and OS-level process isolation.

## v0.3.3 reliability notes

- Dashboard status is now queried explicitly and polled every three seconds while the WebSocket remains open.
- Durable Object routing answers `get_status` locally and does not forward it to the Agent.
- Stale Agent sockets are removed before accepting a replacement Agent connection.
- Next.js `.next` development cache is cleared at LAN startup so current local `NEXT_PUBLIC_*` settings are compiled into the served client bundle.


## v0.3.4 network selection correction

A reproduced LAN failure showed the startup route selecting `172.16.0.2` while the browser was reaching the laptop through Wi-Fi at `192.168.18.248`. The old launcher used only the source address from `ip route get 1.1.1.1`, then allow-listed only that host in Next.js. A VPN or virtual bridge could therefore make the dashboard advertise an unreachable address and block the actual Wi-Fi origin. The new detector ranks physical interfaces and publishes all active physical LAN addresses to the dev-origin allowlist.
