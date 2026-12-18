# NexBridge v0.3.4 — Security model and limitations

## Isolated execution migration status

Production package-script lifecycle uses Broker `start/read/list/stop`; restart is two separately approved mutations. Plain terminal commands and pasted Bash use bounded Broker one-shot operations. The Agent never receives signed grant tokens and has no production direct-subprocess fallback.

Broker and Executor have explicit runtime entrypoints and hardened systemd templates. Runtime validation requires three distinct non-root UIDs, shared Broker/Executor group membership, root-owned runtime config, a Broker-only Ed25519 private key, a root-owned public key, explicit project grants, read-only project access, and exact Agent/Executor systemd cgroup membership. The Executor generates a fresh in-memory instance ID on each start and returns it only to the authenticated Broker.

PR #26 implements full-project immutable snapshots and Landlock execution isolation:

- Broker computes a deterministic full-project SHA-256 before owner approval and displays the digest. Signed grant schema v2 binds the digest to the request, argv/cwd, project, Executor instance, nonce, and expiry.
- Executor independently recomputes the source digest, consumes the grant, copies the project through descriptor-relative no-follow operations, hashes the exact copied bytes, and rejects any mismatch.
- Symlink escapes/dangling links, special files, changing entries, path races, and configured tree limits fail closed. Hardlinks are copied as independent files.
- Every one-shot and managed command uses the same launcher. It requires Landlock ABI 6+, makes the approved snapshot read-only to the child, grants writes only to the per-execution workspace, scopes signals/abstract sockets, sets no_new_privs, and installs an inherited seccomp filter.
- The Executor systemd template mounts source projects read-only, uses private snapshot/workspace state directories, disables network, restricts address families and namespaces, and retains strict capability/device/cgroup controls.
- Workspaces are ephemeral and are never written back automatically. One-shot workspaces are deleted after completion; managed workspaces are deleted after process stop/exit.
- Remote Git operations and local Git mutations are disabled in hardened mode until destination-bound egress/credentials and an owner-approved workspace export/apply flow exist. User commands cannot create sockets or use local IPC/network in this mode; development servers that require socket APIs are unsupported.

These are repository changes and CI/Linux integration tests, not a real host deployment. Fixed abstract Broker/Executor socket names still allow pre-bind denial-of-service. Landlock does not completely hide filesystem metadata. Root provisioning, key rotation, tamper-evident audit, safe Git egress/export, adversarial multi-UID Ubuntu validation, and independent security review remain outstanding. **Production remains NO-GO.**

## Current controls

- Agent project discovery is non-recursive under `~/Downloads`, excludes symlink folders/manifests and requires a regular `package.json`.
- Project paths are freshly resolved and must be immediate children of the approved project root.
- Package scripts are re-read from `package.json` immediately before launch.
- Process execution is managed as separate process groups with Stop/Restart, PID/status tracking, stdout/stderr capture and bounded output history.
- Git Manager uses fixed Git argument arrays and validates branch/message input. In LAN development mode it may perform approved Git mutations; hardened Broker/Executor mode blocks remote Git and local mutations until safe egress and explicit workspace export/apply exist.
- The dashboard approval flag is only a first-layer UI safeguard. In development mode, local execution uses a fresh one-time challenge through the Ubuntu host's controlling terminal (`/dev/tty`). In production mode, the Agent asks the owner Broker for approval and the Executor consumes the one-time grant; the Agent never receives the grant. The command preview escapes terminal control and formatting characters to prevent ANSI/bidi spoofing.
- Local bearer tokens are generated during setup and stored in owner-only configuration files. The Agent sends its token in an Authorization header rather than a URL query string. In production Access mode, the Agent also uses a Cloudflare Access Service Token; the browser dashboard uses its relay-host Access session cookie and no longer sends a Dashboard token in its WebSocket URL. Local LAN mode retains the browser-visible Dashboard token.

## Execution modes and limitations

### LAN development mode

Managed local development commands use a transient `systemd-run --user --scope` sandbox. It requires an unprivileged Agent account and a private user namespace, applies `NoNewPrivileges=yes`, `PrivateUsers=yes`, `ProtectSystem=strict`, and writable paths for the selected project and per-project cache. If the user systemd manager or required namespace support is unavailable, execution fails closed.

This development sandbox retains network access for Git, package installation, and development servers. It runs under the same Ubuntu UID and can read files that UID can read. It is not a complete security boundary; do not store secrets in readable locations while running untrusted project scripts.

### Hardened Broker/Executor mode

- All command paths run in a per-execution writable workspace derived from the exact owner-approved content-addressed snapshot. The source project is never modified automatically.
- Landlock ABI 6+ and seccomp are mandatory. Unsupported kernels or any sandbox setup failure prevent execution; there is no unsandboxed fallback.
- The child may read/execute the approved snapshot and required runtime files, and may write only inside its own workspace. Signal and abstract-socket scopes prevent cross-domain signaling and abstract IPC.
- The Executor service runs in a private network namespace, allows AF_UNIX for its own Broker IPC, and applies namespace restrictions. The command launcher then denies socket creation and process-introspection syscalls to user code.
- The workspace is deleted after a one-shot command completes or a managed process exits/stops. There is no export/apply feature yet, so generated files and local Git metadata do not persist in the source project.
- Git fetch/pull/push and stage/commit/checkout are disabled. Remote Git needs destination-bound credentials/egress; local mutations need an explicit owner-approved workspace export/apply workflow.
- Dev servers and other commands requiring socket APIs are not supported in this hardened mode.
- Landlock does not hide all metadata (for example every stat/permission query). If metadata confidentiality between projects is required, per-project UIDs or mount namespaces are still needed.
- Broker/Executor currently use fixed abstract socket names. SO_PEERCRED prevents spoofing but does not prevent local pre-bind denial-of-service.

### Shared risks

A user-approved command or package script can execute arbitrary code within its allowed snapshot/workspace. The snapshot protects the approved input and prevents writes to the source/sibling projects; it does not make untrusted code trustworthy. Output/resource limits, audit, key lifecycle, host provisioning, and independent security review remain release gates.

Managed command stdin is closed, so password prompts, interactive `sudo`, terminal editors and TUI applications are not supported. Do not put secrets or passwords into a pasted command block.

## LAN-only prototype limitations

- In LAN/local-token mode, the Dashboard token is delivered to browser JavaScript. Production Access mode does not embed that token.
- LAN dashboard uses HTTP and `ws://` without TLS.
- Built-in account login/MFA and multi-user isolation are not included. The Cloudflare dashboard Worker now applies an approximate HTTP rate limit of 120 requests per minute per source IP and Cloudflare location across page, asset, and other HTTP requests; it returns 429 when exceeded and fails closed with 503 if the binding or trusted client IP is unavailable. Shared NAT users can share a bucket, and the limit is not a strict global quota. A remotely retained audit trail is now written to the relay Durable Object's persistent storage before a command is forwarded. The Agent sends host TTY approval outcomes and the relay records execution results. Records contain verified operator identity, request IDs, operation metadata, approval outcome and execution result, but not raw command contents or secrets. The Worker exposes no audit read/delete endpoint; retention is capped at 10,000 records and 90 days. Cloudflare account administrators can still delete the Worker or Durable Object, so this is remote retention resistant to compromise of the Ubuntu Agent account, not cryptographic immutability or protection against a Cloudflare account administrator. In production Access mode, the relay Worker can require hostname-based Cloudflare Access, validate the dashboard email against `ACCESS_ALLOWED_EMAILS`, and stamp the verified email onto each command. This is opt-in and must be configured/tested on both hostnames; local mode has no verified remote identity. Agent-host TTY approval remains an additional out-of-band safeguard. The relay Worker applies approximate Cloudflare Rate Limiting bindings for 60 WebSocket attempts per minute per source IP and 10 command messages per minute per verified Access operator. Limits are per Cloudflare location, not strict global quotas; the IP connection limit can affect users sharing a NAT. The Agent writes a local owner-only JSONL audit trail under `~/.local/state/nexbridge/audit.jsonl` (configurable with `NEXBRIDGE_AUDIT_LOG`) for command requests, approval outcomes, and managed execution results, including the verified operator email when Access mode is active. This log is not tamper-proof against the Ubuntu account running the Agent.
- Process metadata/output history is stored in Agent memory and disappears when Agent restarts.

Do not use router port forwarding, public tunnels, public Wi-Fi or internet exposure until the deployment checklist is complete. For remote access, configure hostname-based Cloudflare Access on both dashboard and relay, enable `REQUIRE_ACCESS_IDENTITY=true`, set an exact `ACCESS_ALLOWED_EMAILS` allowlist, and provide an Agent Service Token. The relay's server-side identity enforcement is implemented but is disabled in local development by default. Stronger OS-level isolation using a dedicated unprivileged Agent account or restricted container/VM with explicitly shared project directories and network controls remains outstanding. The local audit JSONL file remains a useful local forensic aid; remote command requests are separately persisted by the relay Durable Object.


## LAN address selection

The launcher prefers physical Wi-Fi/Ethernet interface addresses and avoids common virtual interfaces when a physical LAN address is available. The selected IP is for convenience only; it is not an access-control boundary. Keep ports 3001 and 8787 on a trusted private LAN and do not expose them publicly.
