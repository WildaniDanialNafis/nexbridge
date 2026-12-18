# Owner Approval Broker and Unix IPC — Stage 2

Status: broker decision core, signed-grant primitives, Linux IPC primitives, an owner-broker listener/client, and an initial broker-only executor request handler are implemented. The broker listener verifies the Agent UID, prompts the owner, and forwards signed grants directly to the executor over an abstract AF_UNIX socket. The executor verifies the broker UID and grant before launching. Neither service is yet wired into the Agent process launcher or provisioned as separate Linux service accounts.

## Owner broker core

`OwnerApprovalBroker` is independent of the relay Agent. It:

1. Requires the project name in an explicit in-memory owner-managed allowlist, validates it as a direct child of the configured grant root, and rejects symlinks. It does not implicitly grant every folder under Downloads.
2. Builds an immutable approval request from request ID, project, allowlisted operation, exact argv digest, and working directory.
3. Displays the exact argument vector through the injected owner-session approval prompt.
4. Issues a short-lived signed grant only after explicit approval.

The current prompt adapter can use the existing TTY approval gate. Remote operator email is displayed only as unverified metadata and is not an authorization input. The broker itself is not started by the Agent and is not yet a systemd service.

## Signed grant

The HMAC envelope binds the request fingerprint, executor instance identity, nonce, issue time, and expiry. The verifier rejects tampering, wrong executor instance, expired/future grants, request mismatch, and replay. The in-memory replay cache expires entries with the grants.

The HMAC secret must be provisioned only to the owner broker and executor (for example via separate systemd credentials). It must never be readable by the relay Agent or dashboard. A fresh executor instance identifier invalidates grants issued for a previous executor process.

## Unix IPC primitives

`unix_ipc.py` provides Linux `SO_PEERCRED` extraction, exact UID checks, and bounded length-prefixed JSON frames. The parser rejects duplicate object keys and non-finite JSON numbers to avoid ambiguous security decisions. This is not yet a listening socket or complete broker/executor transport. Socket ownership, parent-directory permissions, group policy, request routing, timeouts, and service lifecycle still need implementation and host validation.

## Explicit non-goals / remaining work

- No signed grant is returned to the Agent; the future broker adapter must send it directly to the executor.
- No executor launch API or process lifecycle proxy is implemented yet.
- The current Agent still owns its existing process launch path and still runs under the interactive Ubuntu UID.
- No dedicated service account, explicit mount namespace/project grant store, or rootless executor container is installed.
- Unit tests prove protocol and socket primitives only, not OS-level isolation or a functioning owner-session service.

The new `broker_service.py` and `executor_service.py` provide the first end-to-end IPC request path, not a complete deployment. The broker accepts only the configured Agent UID, requires an exact fixed request schema, uses the owner prompt, and returns execution results without exposing the signed grant. Linux abstract socket names avoid filesystem socket-path races; SO_PEERCRED remains the authorization boundary. It accepts a single bounded request per connection, checks the broker UID, rebuilds the canonical ApprovalRequest, consumes the signed grant before process launch, strips inherited environment variables, kills the process group on timeout, and returns only bounded output. Its AF_UNIX server refuses to overwrite an existing socket path. It supports either a private 0600 socket or a 0660 socket whose group is explicitly configured for the broker; in both cases SO_PEERCRED remains the authorization check, and the parent directory must be executor-owned with restrictive permissions. Tests exercise the handler with the current test UID; this does not prove separation between real Linux service accounts. The async broker transport keeps the signed grant inside the broker-to-executor call.

Remaining work before enabling isolated mode: add safe CLI/service entry points and systemd lifecycle units; provision separate non-login Agent and executor UIDs with narrow project grants and broker-only grant-key access; connect all Agent execution and process-lifecycle paths to the broker (including long-running process start/log/read/stop/restart); add a reversible setup/revoke workflow; and run real multi-UID Ubuntu integration tests. The current end-to-end test uses one UID for all roles and proves protocol wiring only, not OS isolation. Do not enable this service or remove the existing local mode yet.

Next: add service entry points and lifecycle management, then migrate Agent execution and process supervision to the broker protocol without a direct-subprocess fallback in isolated mode.


## Executor process lifecycle core

`executor_processes.py` adds an executor-local process table for the next integration stage. It starts argv-only processes with closed stdin, bounded active/history counts, a bounded sequence-numbered output ring buffer, a hard runtime ceiling, process-group termination, and project-bound opaque process IDs. Output is drained independently so a noisy child cannot block its process supervisor. Read and stop operations require the exact project that owns the process ID.

This module is currently a tested core, not yet connected to `ExecutorRequestHandler`, the broker IPC protocol, or `ProcessManager`. The existing Agent still launches managed processes directly. Do not enable isolated execution or interpret these unit tests as proof of a brokered process lifecycle. Next integration work must make start/stop owner-approved, make read/status broker-proxied and non-mutating, keep grants broker-to-executor only, and route every Agent execution path through that boundary with no direct-subprocess fallback in isolated mode.
