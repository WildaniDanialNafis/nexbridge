# Owner Approval Broker and Executor IPC

Status: foundational broker/executor IPC and an executor-local process controller exist, but the Agent is not yet migrated to them. This is not an enabled isolation mode and must not be deployed as one.

## Implemented components

- `approval_protocol.py`: canonical project/request validation and short-lived HMAC grants bound to request ID, project, operation, exact argv/cwd digest, executor instance, nonce, and expiry. Grants are one-use and stay broker-to-executor.
- `unix_ipc.py`: bounded length-prefixed JSON, duplicate-key/non-finite rejection, and Linux `SO_PEERCRED`.
- `broker_service.py`: owner broker listener checks Agent UID, validates a fixed request schema, prompts the owner, and forwards a signed grant directly to the executor. The Agent receives only a result.
- `executor_service.py`: broker-UID-only execution endpoint, validates and consumes the grant, launches argv without a shell, uses a minimal environment, bounds captured output/runtime, and kills the process group on timeout.
- `executor_processes.py`: executor-local long-running process table with bounded active/history counts, bounded sequence-numbered output, runtime ceiling, opaque IDs, project-bound read/stop, and process-group cleanup.
- `executor_process_control.py`: executor-local authorization facade over `ExecutorProcessTable` for process start/read/stop. Start and stop require a matching `ApprovalRequest`; read is non-mutating and remains project-bound. The current executor request handler does **not** invoke this controller, and the current broker protocol does **not** expose process-lifecycle RPCs. The facade must only be called after the executor transport has consumed the corresponding signed grant.

## Important limitations

1. **Not connected to Agent yet.** `ProcessManager` still starts and supervises processes directly. Git status/action capture also still launches subprocesses directly. No isolated-mode switch currently routes these operations through the broker, and no fail-closed isolated-mode startup exists yet.
2. **Process controller is not a transport.** `ExecutorProcessController` is a tested service-layer boundary only. It is not wired into `ExecutorRequestHandler`, broker RPC schemas, or Agent process log/read/stop/restart messages.
3. **Package script integrity is incomplete.** The current approval request digest covers argv and cwd, not the contents of `package.json` or the resolved script body. A changed script body could therefore differ from what the owner reviewed. Do not claim package-script execution is safe until script content is included in the signed approval fingerprint and revalidated immediately before launch.
4. **No real UID separation.** Tests use the current test UID. The Agent still runs under the interactive Ubuntu account; there are no dedicated non-login Agent/executor accounts, systemd units, credential provisioning, or project ACL/grant/revoke workflow.
5. **Filesystem race hardening remains.** Canonical path and symlink checks exist, but a real host deployment still needs a race-safe project-directory handoff and explicit parent ownership/permissions.
6. **No host integration proof.** No multi-UID Ubuntu tests have established that a compromised Agent cannot read owner files, access grant keys, or reach executor resources outside explicit project grants.

## Required next integration

- Add a bounded broker/executor RPC protocol for process start, read/status, and stop. Start and stop must require owner approval and a one-time grant; read/status must authenticate the broker and bind process ID to the granted project.
- Extend the protocol for restart as two explicit approved operations (stop then start), never as an Agent-side bypass.
- Migrate every Agent execution path, including package scripts, terminal/Bash, Git actions, and process lifecycle, behind the broker client. In isolated mode, missing broker/executor connectivity must fail closed; never fall back to Agent-side subprocess execution.
- Bind package-script approval to the exact script body/hash and verify it again in the executor immediately before launch.
- Add service entry points, interactive owner TTY prompt, hardened systemd units, fresh executor instance identity, and root-managed broker/executor-only grant-key credentials.
- Provision separate non-login Agent and executor identities with narrowly scoped project access. Do not recursively chown/chmod `~/Downloads`; use explicit grants and a reversible revoke workflow.
- Run real multi-UID Ubuntu integration tests for peer UID rejection, project confinement, symlink/path swaps, grant replay/mismatch/expiry, broker/executor outage, audit failure, process cleanup, and Agent inability to read owner credentials.

Keep the existing local development workflow available. Do not enable isolated mode, install services, change host permissions, merge, or deploy until the above integration and host tests pass.
