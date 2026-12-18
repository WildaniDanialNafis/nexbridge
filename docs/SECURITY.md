# NexBridge v0.3.4 — Security model and limitations

## Isolated execution migration status

Production package-script lifecycle uses Broker `start/read/list/stop`; restart is two separately approved mutations. Plain terminal commands and pasted Bash use bounded Broker one-shot operations. Git status/read views use owner-approved read-only command requests; Git mutations use strict operation-to-argv validation. The Agent never receives the signed grant. Production startup requires an explicit Broker socket, Broker UID, and configured project discovery list.

Broker and Executor now have explicit runtime entrypoints, and hardened Agent/Executor systemd unit templates are included. Runtime startup validates three distinct non-root UIDs, shared Broker/Executor group membership, root-owned 0640 configuration and grant-key files, explicit project grants, and role-specific project permissions. The Broker intentionally runs in the foreground under its dedicated UID with the owner's controlling TTY; no detached Broker unit is provided. These are code/configuration templates only: no users, groups, ACLs, secrets, installation paths, or systemd units have been provisioned on a real host. Immutable Executor-owned snapshots, TOCTOU closure, adversarial multi-UID Ubuntu tests, secure Git remote/credential binding, tamper-evident audit/key lifecycle, and independent security review remain missing. **Production remains NO-GO.**


## Current controls

- Agent project discovery is non-recursive under `~/Downloads`, excludes symlink folders/manifests and requires a regular `package.json`.
- Project paths are freshly resolved and must be immediate children of the approved project root.
- Package scripts are re-read from `package.json` immediately before launch.
- Process execution is managed as separate process groups with Stop/Restart, PID/status tracking, stdout/stderr capture and bounded output history.
- Git Manager uses fixed Git argument arrays, validates branch/message input, uses fast-forward-only pull, and requires approval for mutating actions.
- The dashboard approval flag is only a first-layer UI safeguard. In development mode, local execution uses a fresh one-time challenge through the Ubuntu host's controlling terminal (`/dev/tty`). In production mode, the Agent asks the owner Broker for approval and the Executor consumes the one-time grant; the Agent never receives the grant. The command preview escapes terminal control and formatting characters to prevent ANSI/bidi spoofing.
- Local bearer tokens are generated during setup and stored in owner-only configuration files. The Agent sends its token in an Authorization header rather than a URL query string. In production Access mode, the Agent also uses a Cloudflare Access Service Token; the browser dashboard uses its relay-host Access session cookie and no longer sends a Dashboard token in its WebSocket URL. Local LAN mode retains the browser-visible Dashboard token.

## Critical limitation: full shell remains powerful despite partial OS sandboxing

Managed project commands now launch through a transient `systemd-run --user --scope` sandbox. It requires an unprivileged Agent account and a private user namespace, applies `NoNewPrivileges=yes`, `PrivateUsers=yes`, `ProtectSystem=strict`, and `ReadWritePaths=` only for the selected project and a per-project NexBridge cache, plus private temporary/device namespaces and kernel hardening. If `systemd-run`, the user systemd manager, or required namespace support is unavailable, execution fails closed. Package-manager caches are redirected into the private per-project cache. Network access is intentionally retained for Git, package installation, and development servers.

This is meaningful filesystem and privilege reduction, but **not a complete security boundary**. The process still runs under the same Ubuntu UID, can read files that UID can read, and can send data over the network. Do not store secrets in readable locations while running untrusted project scripts. A dedicated unprivileged Agent account with only explicitly shared project directories, or a separately restricted container/VM, remains required before public remote access.

Managed command stdin is closed, so password prompts, interactive `sudo`, terminal editors and TUI applications are not supported. The local approval prompt uses the Agent's controlling terminal separately from command stdin. Do not put secrets or passwords into a pasted command block.

GitHub authentication is not stored by NexBridge. Git inherits the local credential helper, Git config and SSH agent. Interactive Git prompts are disabled in managed processes; configure credentials locally before Fetch/Pull/Push.

## LAN-only prototype limitations

- In LAN/local-token mode, the Dashboard token is delivered to browser JavaScript. Production Access mode does not embed that token.
- LAN dashboard uses HTTP and `ws://` without TLS.
- Built-in account login/MFA and multi-user isolation are not included. The Cloudflare dashboard Worker now applies an approximate HTTP rate limit of 120 requests per minute per source IP and Cloudflare location across page, asset, and other HTTP requests; it returns 429 when exceeded and fails closed with 503 if the binding or trusted client IP is unavailable. Shared NAT users can share a bucket, and the limit is not a strict global quota. A remotely retained audit trail is now written to the relay Durable Object's persistent storage before a command is forwarded. The Agent sends host TTY approval outcomes and the relay records execution results. Records contain verified operator identity, request IDs, operation metadata, approval outcome and execution result, but not raw command contents or secrets. The Worker exposes no audit read/delete endpoint; retention is capped at 10,000 records and 90 days. Cloudflare account administrators can still delete the Worker or Durable Object, so this is remote retention resistant to compromise of the Ubuntu Agent account, not cryptographic immutability or protection against a Cloudflare account administrator. In production Access mode, the relay Worker can require hostname-based Cloudflare Access, validate the dashboard email against `ACCESS_ALLOWED_EMAILS`, and stamp the verified email onto each command. This is opt-in and must be configured/tested on both hostnames; local mode has no verified remote identity. Agent-host TTY approval remains an additional out-of-band safeguard. The relay Worker applies approximate Cloudflare Rate Limiting bindings for 60 WebSocket attempts per minute per source IP and 10 command messages per minute per verified Access operator. Limits are per Cloudflare location, not strict global quotas; the IP connection limit can affect users sharing a NAT. The Agent writes a local owner-only JSONL audit trail under `~/.local/state/nexbridge/audit.jsonl` (configurable with `NEXBRIDGE_AUDIT_LOG`) for command requests, approval outcomes, and managed execution results, including the verified operator email when Access mode is active. This log is not tamper-proof against the Ubuntu account running the Agent.
- Process metadata/output history is stored in Agent memory and disappears when Agent restarts.

Do not use router port forwarding, public tunnels, public Wi-Fi or internet exposure until the deployment checklist is complete. For remote access, configure hostname-based Cloudflare Access on both dashboard and relay, enable `REQUIRE_ACCESS_IDENTITY=true`, set an exact `ACCESS_ALLOWED_EMAILS` allowlist, and provide an Agent Service Token. The relay's server-side identity enforcement is implemented but is disabled in local development by default. Stronger OS-level isolation using a dedicated unprivileged Agent account or restricted container/VM with explicitly shared project directories and network controls remains outstanding. The local audit JSONL file remains a useful local forensic aid; remote command requests are separately persisted by the relay Durable Object.


## LAN address selection

The launcher prefers physical Wi-Fi/Ethernet interface addresses and avoids common virtual interfaces when a physical LAN address is available. The selected IP is for convenience only; it is not an access-control boundary. Keep ports 3001 and 8787 on a trusted private LAN and do not expose them publicly.
