# NexBridge v0.3.4 — Security model and limitations

## Current controls

- Agent project discovery is non-recursive under `~/Downloads`, excludes symlink folders/manifests and requires a regular `package.json`.
- Project paths are freshly resolved and must be immediate children of the approved project root.
- Package scripts are re-read from `package.json` immediately before launch.
- Process execution is managed as separate process groups with Stop/Restart, PID/status tracking, stdout/stderr capture and bounded output history.
- Git Manager uses fixed Git argument arrays, validates branch/message input, uses fast-forward-only pull, and requires approval for mutating actions.
- The v0.3.2 Command Console supports pasted multi-line Bash scripts, shell chaining, pipes, redirects and normal Bash syntax. The dashboard presents the script and requires an explicit confirmation before sending it; the Agent also requires the approval flag.
- Local bearer tokens are generated during setup and stored in owner-only configuration files. The Agent sends its token in an Authorization header rather than a URL query string. The browser dashboard still sends its token in the WebSocket URL because browser WebSocket clients cannot set arbitrary headers; the dashboard must remain behind Cloudflare Access and request URLs must not be logged.

## Critical limitation: full shell is powerful, not sandboxed

Bash runs with the normal permissions of the Ubuntu account that started NexBridge. A script can `cd` outside the selected project and can read, modify or delete any file that account can access. It can also start network connections or execute other installed programs. Project selection is a working-directory convenience, **not an OS security boundary**. Review every pasted command block and use only repositories and scripts you trust.

The Bash process is non-interactive in v0.3.2. stdin is closed, so password prompts, interactive `sudo`, terminal editors and TUI applications are not supported. Do not put secrets or passwords into a pasted command block.

GitHub authentication is not stored by NexBridge. Git inherits the local credential helper, Git config and SSH agent. Interactive Git prompts are disabled in managed processes; configure credentials locally before Fetch/Pull/Push.

## LAN-only prototype limitations

- Dashboard bearer token is delivered to browser JavaScript.
- LAN dashboard uses HTTP and `ws://` without TLS.
- No account login, MFA, server-side approval identity, dashboard HTTP rate limiting, tamper-resistant audit service or multi-user isolation. The relay Worker applies an approximate Cloudflare Rate Limiting binding of 60 WebSocket attempts per minute per source IP and Cloudflare location; it is not a strict global limit and can affect users sharing a NAT. The Agent writes a local owner-only JSONL audit trail under `~/.local/state/nexbridge/audit.jsonl` (configurable with `NEXBRIDGE_AUDIT_LOG`) for command requests, the dashboard approval flag, and managed execution outcomes. This log is not tamper-proof against the Ubuntu account running the Agent and does not establish a verified operator identity.
- Process metadata/output history is stored in Agent memory and disappears when Agent restarts.

Do not use router port forwarding, public tunnels, public Wi-Fi or internet exposure. Before remote access, add strong user authentication, TLS-only transport, server-side authorization/approval, rate limiting, a remotely retained/tamper-resistant audit trail tied to a verified operator identity, and OS-level isolation (for example, a dedicated unprivileged user or container with filesystem and network controls). The local audit JSONL file is a useful forensic aid, not a substitute for those controls.


## LAN address selection

The launcher prefers physical Wi-Fi/Ethernet interface addresses and avoids common virtual interfaces when a physical LAN address is available. The selected IP is for convenience only; it is not an access-control boundary. Keep ports 3001 and 8787 on a trusted private LAN and do not expose them publicly.
