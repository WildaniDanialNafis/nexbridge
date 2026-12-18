# NexBridge v0.3.4 — Security model and limitations

## Isolated execution migration status

Production package-script lifecycle uses Broker `start/read/list/stop`; restart is two separately approved mutations. Plain terminal commands and pasted Bash use bounded Broker one-shot operations. Git status/read views use owner-approved read-only command requests; Git mutations use strict operation-to-argv validation. The Agent never receives the signed grant. Production startup requires an explicit Broker socket, Broker UID, and configured project discovery list.

Broker and Executor runtime entrypoints, persistent grant replay storage, Executor systemd user-scope command sandboxing, and hardened Agent/Executor systemd unit templates now exist in the repository. They have not been installed or validated on a real Ubuntu host; no service users/groups, ACLs, mounts, keys, or units were created. Immutable Executor-owned snapshots, source-tree TOCTOU closure, adversarial multi-UID Ubuntu tests, secure Git remote/config binding, credential rotation, and independent security review remain outstanding. One-shot terminal/Bash output is bounded and returned after completion; package scripts use the managed process API. **Production remains NO-GO.**


## Current controls

- Development Agent project discovery is non-recursive under `~/Downloads`. Production Agent discovery uses an explicit root-owned metadata mirror bind-mounted over the real project path; the Agent sees only project names, `package.json`, and lockfile/dependency presence markers. Startup verifies the mirror's ownership/modes and read-only bind mount.
- Project paths are freshly resolved and must be immediate children of the approved project root.
- The owner Broker and Executor re-read the real project's `package.json` immediately before launch; the Agent's metadata mirror may be stale and is never an execution authority.
- Process execution is managed as separate process groups with Stop/Restart, PID/status tracking, stdout/stderr capture and bounded output history.
- Git Manager uses fixed Git argument arrays, validates branch/message input, uses fast-forward-only pull, and requires approval for mutating actions.
- The dashboard approval flag is only a first-layer UI safeguard. In development mode, local execution uses a fresh one-time challenge through the Ubuntu host's controlling terminal (`/dev/tty`). In production mode, the Agent asks the owner Broker for approval and the Executor consumes the one-time grant; the Agent never receives the grant. The command preview escapes terminal control and formatting characters to prevent ANSI/bidi spoofing.
- Local bearer tokens are generated during setup and stored in owner-only configuration files. The Agent sends its token in an Authorization header rather than a URL query string. In production Access mode, the Agent also uses a Cloudflare Access Service Token; the browser dashboard uses its relay-host Access session cookie and no longer sends a Dashboard token in its WebSocket URL. Local LAN mode retains the browser-visible Dashboard token.

## Critical limitation: full shell remains powerful despite OS sandboxing

### Development mode

Development commands use a local `systemd-run --user --scope` sandbox under the logged-in developer's Ubuntu identity. It applies `NoNewPrivileges`, `PrivateUsers`, `ProtectSystem=strict`, and project/cache-only write paths, but it is not a separate service identity. It can still read files accessible to that developer UID and retains network access. Do not use development mode for untrusted remote operators.

### Production service templates

Production commands are routed through the separate Executor service and transient Executor-owned systemd user scopes. The Agent runs under a different non-login UID, sees only the metadata mirror, and cannot access the approval-key directory or Executor socket. The Executor service owns the grant key, persistent replay database, and process table. Each command scope receives write access only to its selected project and cache; other granted projects/caches, the grant key, replay database, service socket/configuration, Executor user-manager runtime directory, and owner home are hidden. It uses `NoNewPrivileges`, `PrivateUsers`, `ProtectSystem=strict`, `ProtectHome`, private temporary/device namespaces, process/kernel hardening, and removes the user-manager bus environment from the command.

These are repository entrypoints and templates, **not host-validated isolation evidence**. No service identities, groups, ACLs, mounts, keys, or units have been provisioned. Immutable project snapshots and source-tree TOCTOU closure remain missing. The command scope is not a container/VM; it retains network access and may read world-readable host files. Host-level adversarial multi-UID Ubuntu tests and independent review are mandatory. Production remains **NO-GO**.

Managed command stdin is closed, so password prompts, interactive `sudo`, terminal editors and TUI applications are not supported. The owner Broker approval prompt requires the owner's controlling terminal separately from command stdin. Do not put secrets or passwords into a pasted command block.

Development Git inherits the developer's local Git config/credential helper. Production Executor one-shot commands disable Git hooks, fsmonitor, system Git config, and credential helpers. Secure remote credential provisioning and binding the resolved remote/config to approval are still missing; authenticated Fetch/Pull/Push may fail closed.

## LAN-only prototype limitations

- In LAN/local-token mode, the Dashboard token is delivered to browser JavaScript. Production Access mode does not embed that token.
- LAN dashboard uses HTTP and `ws://` without TLS.
- Built-in account login/MFA and multi-user isolation are not included. The Cloudflare dashboard Worker now applies an approximate HTTP rate limit of 120 requests per minute per source IP and Cloudflare location across page, asset, and other HTTP requests; it returns 429 when exceeded and fails closed with 503 if the binding or trusted client IP is unavailable. Shared NAT users can share a bucket, and the limit is not a strict global quota. A remotely retained audit trail is now written to the relay Durable Object's persistent storage before a command is forwarded. The Agent sends host TTY approval outcomes and the relay records execution results. Records contain verified operator identity, request IDs, operation metadata, approval outcome and execution result, but not raw command contents or secrets. The Worker exposes no audit read/delete endpoint; retention is capped at 10,000 records and 90 days. Cloudflare account administrators can still delete the Worker or Durable Object, so this is remote retention resistant to compromise of the Ubuntu Agent account, not cryptographic immutability or protection against a Cloudflare account administrator. In production Access mode, the relay Worker can require hostname-based Cloudflare Access, validate the dashboard email against `ACCESS_ALLOWED_EMAILS`, and stamp the verified email onto each command. This is opt-in and must be configured/tested on both hostnames; local mode has no verified remote identity. Agent-host TTY approval remains an additional out-of-band safeguard. The relay Worker applies approximate Cloudflare Rate Limiting bindings for 60 WebSocket attempts per minute per source IP and 10 command messages per minute per verified Access operator. Limits are per Cloudflare location, not strict global quotas; the IP connection limit can affect users sharing a NAT. In development mode, the Agent writes a local owner-only JSONL audit trail under `~/.local/state/nexbridge/audit.jsonl`. The production Agent unit directs this log to `/var/lib/nexbridge-agent/audit.jsonl`; both paths are configurable with `NEXBRIDGE_AUDIT_LOG`. Records cover command requests, approval outcomes, and managed execution results, including the verified operator email when Access mode is active. This log is not tamper-proof against the Ubuntu account running the Agent.
- Process metadata/output history is stored in Agent memory and disappears when Agent restarts.

Do not use router port forwarding, public tunnels, public Wi-Fi or internet exposure until the deployment checklist is complete. For remote access, configure hostname-based Cloudflare Access on both dashboard and relay, enable `REQUIRE_ACCESS_IDENTITY=true`, set an exact `ACCESS_ALLOWED_EMAILS` allowlist, and provide an Agent Service Token. The relay's server-side identity enforcement is implemented but is disabled in local development by default. Stronger OS-level isolation using a dedicated unprivileged Agent account or restricted container/VM with explicitly shared project directories and network controls remains outstanding. The local audit JSONL file remains a useful local forensic aid; remote command requests are separately persisted by the relay Durable Object.


## LAN address selection

The launcher prefers physical Wi-Fi/Ethernet interface addresses and avoids common virtual interfaces when a physical LAN address is available. The selected IP is for convenience only; it is not an access-control boundary. Keep ports 3001 and 8787 on a trusted private LAN and do not expose them publicly.
