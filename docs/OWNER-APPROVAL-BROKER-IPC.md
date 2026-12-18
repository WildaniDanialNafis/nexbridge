# Owner Approval Broker and Executor IPC

Status: bounded executor process-lifecycle RPC primitives now exist, but the relay-facing Agent is not migrated to them. This is not an enabled isolation mode and must not be deployed as one.

## Implemented components

- `approval_protocol.py`: canonical project/request validation and short-lived HMAC grants bound to request ID, project, operation, exact argv/cwd digest, package manifest bytes for `package_script`, executor instance, nonce, and expiry. Grants are one-use.
- `unix_ipc.py`: bounded length-prefixed JSON, duplicate-key/non-finite rejection, and Linux `SO_PEERCRED`.
- `broker_service.py`: owner broker listener authenticates the Agent UID, enforces an explicit project allowlist and a bounded request-ID replay guard for mutations, prompts the owner for mutating operations, and forwards signed grants directly to the Executor. The Agent receives results only. The lifecycle RPC actions are `start`, `read`, `list`, and `stop`.
- `approval_broker.py`: package-script approval displays JSON-escaped argv and script body, package manifest SHA-256, and approval fingerprint to the owner prompt; terminal control sequences cannot be injected through command text. It rejects malformed package-manager invocations and changed manifest content while preparing approval.
- `executor_service.py`: broker-UID-only execution endpoint. The legacy one-shot route is restricted to terminal/Bash/Git operations; package-script start and process stop/restart cannot use it. Process lifecycle RPC dispatch is strict and fails closed unless an executor-local process controller is explicitly configured. Start/stop grants are consumed by the executor-local process controller before process-table mutation; read/list reject grants and extra fields.
- `executor_processes.py`: executor-local long-running process table with bounded active/history counts, bounded sequence-numbered output, runtime ceiling, opaque IDs, project-bound read/stop, and process-group cleanup.
- `executor_process_control.py`: executor-local controller enforces an explicit project allowlist, validates that start requests name a real package-manager script, and binds start/stop to the exact approval request. Read/list remain project-bound and non-mutating.

## Important limitations

1. **Agent is not migrated.** Production mode fails closed before direct Agent subprocess execution. The Agent does not yet call `request_process_rpc`, and dashboard process start/read/log/stop/restart messages are not routed through the broker. This RPC layer alone does not make the product usable in isolated production mode.
2. **Runtime service wiring is incomplete.** The repository still needs hardened Broker and Executor service entry points that load explicit UIDs, socket paths, project allowlists, and credentials. An executor handler without an explicitly configured `ExecutorProcessController` rejects lifecycle RPCs.
3. **Restart is not an RPC action.** It must be implemented as two separately approved operations: stop the exact process ID, then start the exact approved package script. There must be no Agent-side bypass.
4. **Filesystem TOCTOU remains.** Package manifest bytes are bound into approval and revalidated by the Executor/controller, but the package manager later reopens project files. An immutable executor-owned snapshot is still required to guarantee the executed bytes are the approved bytes.
5. **No real UID separation.** Current tests use the same test UID for Agent, Broker, and Executor. There are no dedicated non-login service identities, systemd units, root-managed credential provisioning, or reversible project grant/revoke workflow.
6. **Filesystem race hardening remains.** Canonical path and symlink checks exist, but a real host deployment still needs race-safe snapshot handoff and explicit parent ownership/permissions.
7. **No host integration proof.** Multi-UID Ubuntu tests have not established that a compromised Agent cannot read owner files, access grant keys, or reach executor resources outside explicit project grants.

## Required next integration

- Add Broker and Executor service entry points, hardened systemd units, fresh executor instance identity, and Broker/Executor-only grant-key credentials.
- Migrate Agent package scripts to Broker `start`; migrate process listing/log replay to Broker `list/read`; migrate stop to the separately approved Broker `stop`; implement restart as separately approved stop then start.
- Migrate terminal/Bash and all Git status/actions through the same Broker→Executor boundary. No production path may fall back to direct Agent subprocess execution.
- Build immutable executor-owned snapshots that include package.json, lockfiles, package manager inputs, and all executed project bytes; close symlink/path-swap and TOCTOU races.
- Provision separate non-login Agent/Broker/Executor identities with narrowly scoped project access. Do not recursively chown/chmod `~/Downloads`; use explicit grants and a reversible revoke workflow.
- Run real multi-UID Ubuntu integration tests for peer UID rejection, project confinement, symlink/path swaps, grant replay/mismatch/expiry, Broker/Executor outage, audit failure, process cleanup, and Agent inability to read owner credentials.

Keep the existing local development workflow available. Do not enable isolated mode, install services, change host permissions, merge, or deploy until the above integration and host tests pass. Production remains **NO-GO**.