# Owner Approval Broker and Executor IPC

Status: the Agent now routes package-script lifecycle operations through the owner Broker and Executor when running in production mode. This is a partial migration, not an enabled or production-ready isolation deployment.

## Implemented components

- `approval_protocol.py`: canonical project/request validation and short-lived HMAC grants bound to request ID, project, operation, exact argv/cwd digest, package manifest bytes for `package_script`, executor instance, nonce, and expiry. Grants are one-use.
- `unix_ipc.py`: bounded length-prefixed JSON, duplicate-key/non-finite rejection, and Linux `SO_PEERCRED`.
- `broker_service.py`: owner broker listener authenticates the Agent UID, enforces an explicit project allowlist and a bounded request-ID replay guard for mutations, prompts the owner for mutating operations, and forwards signed grants directly to the Executor. The Agent receives results only. Lifecycle RPC actions are `start`, `read`, `list`, and `stop`.
- `approval_broker.py`: package-script approval displays JSON-escaped argv and script body, package manifest SHA-256, and approval fingerprint to the owner prompt; terminal control sequences cannot be injected through command text.
- `executor_service.py`: broker-UID-only execution endpoint. Legacy one-shot execution remains restricted to explicitly enumerated terminal/Bash/Git operations. Process lifecycle RPC dispatch fails closed unless an executor-local process controller is explicitly configured.
- `executor_process_control.py` and `executor_processes.py`: Executor-local process lifecycle, project-bound read/list/stop, bounded output/history/runtime, one-use grant consumption, and process-group cleanup.
- `agent.py`: production package-script start uses Broker `start`; process listing uses Broker `list`; output/status polling uses Broker `read`; stop uses separately approved Broker `stop`; restart is two distinct owner-approved operations (stop then start). The Agent-facing client has no grant-token parameter or return value. The Agent requires `NEXBRIDGE_BROKER_SOCKET`, `NEXBRIDGE_BROKER_UID`, and `NEXBRIDGE_BROKER_PROJECTS` in production mode.

## Scope of this migration

Only package-script process lifecycle is migrated in this milestone. Production execution of terminal commands, pasted Bash scripts, and Git status/actions remains fail-closed and is not silently redirected to the old Agent subprocess path. Folder/project discovery remains local filesystem metadata access. The configured Agent project list is a client-side discovery filter; the Broker and Executor allowlists remain authoritative.

## Remaining blockers — production NO-GO

1. **Other Agent execution paths are not migrated.** Terminal, Bash, and Git operations still need strict Broker/Executor routing with suitable one-shot or managed-process semantics. No production path may fall back to Agent-side subprocess execution.
2. **Runtime service wiring is incomplete.** Hardened Broker and Executor service entry points still need explicit UIDs, socket paths, project allowlists, and credentials. The current RPC classes are not a deployed service installation.
3. **Immutable snapshots and TOCTOU remain.** The package manifest is bound to owner approval and revalidated, but the package manager later reopens project files. An immutable Executor-owned snapshot of all executed project bytes and package-manager inputs is required.
4. **No real UID separation.** Tests use the current test UID. Dedicated non-login Agent/Broker/Executor identities, systemd units, root-managed credential provisioning, and reversible project grant/revoke workflows are not yet implemented.
5. **Filesystem race hardening remains.** A race-safe snapshot handoff and explicit parent ownership/permissions still need implementation.
6. **No adversarial Ubuntu host proof.** Multi-UID tests have not established peer-UID rejection, project confinement, symlink/path-swap resistance, grant replay/mismatch/expiry behavior, outage behavior, audit-failure behavior, cleanup, or Agent inability to access owner credentials.
7. **Audit and key lifecycle remain.** Tamper-evident persistence, key rotation/provisioning, and independent security review remain required.

Do not enable isolated mode, install services, change host permissions, merge, or deploy until the remaining integration and host acceptance criteria pass. CI success is not production security proof. Production remains **NO-GO**.
