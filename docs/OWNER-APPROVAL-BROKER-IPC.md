# Owner Approval Broker and Executor IPC

Status: the Agent now routes production execution paths through the owner Broker and Executor. Package-script processes use lifecycle RPC; bounded terminal/Bash/Git commands use one-shot RPC. Runtime entrypoints, persistent Executor grant replay storage, a per-command systemd sandbox, and Agent/Executor systemd unit templates are present in the repository. No services or host permissions have been installed or changed; this is not a production-ready isolation deployment.

## Implemented components

- `approval_protocol.py`: canonical project/request validation and short-lived HMAC grants bound to request ID, project, operation, exact argv/cwd digest, package manifest bytes for `package_script`, executor instance, nonce, and expiry. Git operation labels are additionally bound to strict Git argv shapes. Grants are one-use.
- `unix_ipc.py`: bounded length-prefixed JSON, duplicate-key/non-finite rejection, and Linux `SO_PEERCRED`.
- `broker_service.py`: owner broker listener authenticates the Agent UID, enforces an explicit project allowlist and a bounded request-ID replay guard for mutations, prompts the owner, and forwards signed grants directly to the Executor. The Agent receives results only. One-shot operations and lifecycle RPC actions are separate APIs.
- `approval_broker.py`: package-script approval displays JSON-escaped argv and script body, package manifest SHA-256, and approval fingerprint to the owner prompt; terminal control sequences cannot be injected through command text.
- `executor_service.py`: broker-UID-only execution endpoint. One-shot operations have a bounded runtime and output. Process lifecycle RPC dispatch fails closed unless an executor-local process controller is explicitly configured.
- `executor_process_control.py` and `executor_processes.py`: Executor-local package-script process lifecycle, project-bound read/list/stop, bounded output/history/runtime, one-use grant consumption, and process-group cleanup. The Executor retains package-script identity so an Agent reconnect can still offer restart.
- `agent.py`: production package-script start/list/read/stop/restart uses lifecycle RPC. Plain terminal commands use one-shot `command_console`; pasted Bash uses one-shot `bash_script`; Git status and read-only Git views use owner-approved `command_console`; Git mutations use their matching strictly validated `git_*` operation. The Agent-facing client has no grant-token parameter or return value. The Agent requires `NEXBRIDGE_BROKER_SOCKET`, `NEXBRIDGE_BROKER_UID`, and `NEXBRIDGE_BROKER_PROJECTS` in production mode.

## Execution semantics and limitations

- Package scripts launched through the Script Manager, and simple `<manager> run <script>` terminal commands, use managed Executor processes with output polling, stop, and separately approved restart.
- Other terminal commands and pasted Bash blocks are one-shot Executor operations. They have a maximum 120-second execution window and 48 KiB retained output; output is delivered after the operation completes, not streamed live. Restart re-executes the saved command/script with a fresh owner approval. A completed one-shot cannot be stopped.
- Git status in production is an owner-approved one-shot `git status --porcelain=v1 -b`. The current production response reports branch/upstream/ahead/behind and changed-file categories; remote URL and recent-commit enrichment is not yet included. Git mutations use strict operation-to-argv validation. Git action results do not silently trigger a second owner prompt for an automatic status refresh.
- Executor one-shot commands disable Git hooks, fsmonitor, credential helpers, and system Git config. Secure remote credential provisioning is not yet available, so authenticated fetch/push may fail closed until that path exists.
- The Agent's configured project list is only a client-side discovery filter; Broker and Executor allowlists remain authoritative.
- Missing Broker configuration, Broker outage, invalid response, or rejected RPC fails closed. There is no Agent-side subprocess fallback in production mode.

## Remaining blockers — production NO-GO

1. **Host service provisioning is not complete.** Runtime entrypoints and hardened systemd templates now require explicit Agent/Broker/Executor UIDs, approval group, project root/allowlist, sockets, key path, and replay database. They have not been installed or tested on Ubuntu. No accounts, groups, ACLs, mounts, secrets, or units have been created; owner Broker still requires an interactive terminal.
2. **Immutable snapshots and TOCTOU remain.** The package manifest is bound to owner approval and revalidated, but the package manager and one-shot commands later reopen project files. An immutable Executor-owned snapshot of all executed project bytes and package-manager inputs is required.
3. **No real UID separation evidence.** Unit templates specify separate non-login Agent and Executor identities and an owner-session Broker, but tests still use the current test UID. Actual identities, approval group membership, root-managed key provisioning, project ACLs, and reversible project grant/revoke workflows are not implemented or host-validated.
4. **Filesystem race hardening remains.** Canonical path and symlink checks exist, but a real host deployment still needs a race-safe project-directory handoff and explicit parent ownership/permissions.
5. **No adversarial Ubuntu host proof.** Multi-UID tests have not established peer-UID rejection, project confinement, symlink/path-swap resistance, grant replay/mismatch/expiry behavior, outage behavior, audit-failure behavior, cleanup, or Agent inability to access owner credentials.
6. **Audit and key lifecycle remain.** Tamper-evident persistence, key rotation/provisioning, and independent security review remain required.
7. **Read-only Git metadata is reduced in production.** Remote URL and recent-commit enrichment needs a narrowly scoped read-only Executor API before it can be restored without prompting for each additional query.
8. **Git destination/config binding remains incomplete.** The owner approval binds the exact Git argv, but it does not yet bind a snapshot of `.git/config` or display and sign the resolved remote URL. Do not approve Git network mutations for untrusted repositories until remote destination and config are bound to approval.
9. **Bash is intentionally general-purpose.** A user-approved Bash block can itself invoke Git or other tools; those nested commands are visible in the full script preview but do not receive the dedicated `git_*` argv validator. Do not approve untrusted Bash scripts, and do not treat this path as production-safe until the project snapshot and Git configuration are bound to approval.

Do not enable isolated mode, install services, change host permissions, merge, or deploy until the remaining integration and host acceptance criteria pass. CI success is not production security proof. Production remains **NO-GO**.
