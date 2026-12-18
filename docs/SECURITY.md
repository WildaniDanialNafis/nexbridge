# NexBridge v0.3.4 — Security model and limitations

## Current controls

- Agent project discovery is non-recursive under `~/Downloads`, excludes symlink folders/manifests and requires a regular `package.json`.
- Project paths are freshly resolved and must be immediate children of the approved project root.
- Package scripts are re-read from `package.json` immediately before launch.
- Process execution is managed as separate process groups with Stop/Restart, PID/status tracking, stdout/stderr capture and bounded output history.
- Git Manager uses fixed Git argument arrays, validates branch/message input, uses fast-forward-only pull, and requires approval for mutating actions.
- The dashboard approval flag is treated only as a first-layer UI safeguard. Before executing any package script, terminal command, Bash block, mutating Git action, process stop, or restart, the Agent now requests a fresh one-time challenge confirmation through the Ubuntu host's controlling terminal (`/dev/tty`). The operator must type the exact displayed challenge; a missing TTY or declined challenge fails closed. The command preview escapes terminal control and formatting characters to prevent ANSI/bidi spoofing.
- Local bearer tokens are generated during setup and stored in owner-only configuration files. The Agent sends its token in an Authorization header rather than a URL query string. The browser dashboard still sends its token in the WebSocket URL because browser WebSocket clients cannot set arbitrary headers; the dashboard must remain behind Cloudflare Access and request URLs must not be logged.

## Critical limitation: full shell is powerful, not sandboxed

Managed project commands now launch through a transient `systemd-run --user --scope` sandbox. It requires an unprivileged Agent account and a private user namespace, applies `NoNewPrivileges=yes`, `PrivateUsers=yes`, `ProtectSystem=strict`, and `ReadWritePaths=` only for the selected project and a per-project NexBridge cache, plus private temporary/device namespaces and kernel hardening. If `systemd-run`, the user systemd manager, or required namespace support is unavailable, execution fails closed. Package-manager caches are redirected into the private per-project cache. Network access is intentionally retained for Git, package installation, and development servers.

This is meaningful filesystem and privilege reduction, but **not a complete security boundary**. The process still runs under the same Ubuntu UID, can read files that UID can read, and can send data over the network. Do not store secrets in readable locations while running untrusted project scripts. A dedicated unprivileged Agent account with only explicitly shared project directories, or a separately restricted container/VM, remains required before public remote access.

Managed command stdin is closed, so password prompts, interactive `sudo`, terminal editors and TUI applications are not supported. The local approval prompt uses the Agent's controlling terminal separately from command stdin. Do not put secrets or passwords into a pasted command block.

GitHub authentication is not stored by NexBridge. Git inherits the local credential helper, Git config and SSH agent. Interactive Git prompts are disabled in managed processes; configure credentials locally before Fetch/Pull/Push.

## LAN-only prototype limitations

- Dashboard bearer token is delivered to browser JavaScript.
- LAN dashboard uses HTTP and `ws://` without TLS.
- No account login, MFA, cryptographically verified remote operator identity, dashboard HTTP rate limiting, tamper-resistant remote audit service or multi-user isolation. Agent-host TTY approval provides an out-of-band local confirmation but does not authenticate the remote dashboard user. The relay Worker applies an approximate Cloudflare Rate Limiting binding of 60 WebSocket attempts per minute per source IP and Cloudflare location; it is not a strict global limit and can affect users sharing a NAT. The Agent writes a local owner-only JSONL audit trail under `~/.local/state/nexbridge/audit.jsonl` (configurable with `NEXBRIDGE_AUDIT_LOG`) for command requests, the dashboard approval flag, and managed execution outcomes. This log is not tamper-proof against the Ubuntu account running the Agent and does not establish a verified operator identity.
- Process metadata/output history is stored in Agent memory and disappears when Agent restarts.

Do not use router port forwarding, public tunnels, public Wi-Fi or internet exposure. Before remote access, add strong user authentication, TLS-only transport, server-side authorization bound to a verified Cloudflare Access identity, dashboard HTTP rate limiting, a remotely retained/tamper-resistant audit trail tied to that identity, and stronger OS-level isolation using a dedicated unprivileged Agent account or restricted container/VM with explicitly shared project directories and network controls. The local audit JSONL file is a useful forensic aid, not a substitute for those controls.


## LAN address selection

The launcher prefers physical Wi-Fi/Ethernet interface addresses and avoids common virtual interfaces when a physical LAN address is available. The selected IP is for convenience only; it is not an access-control boundary. Keep ports 3001 and 8787 on a trusted private LAN and do not expose them publicly.
