# Owner Approval Broker and Unix IPC — Stage 2

Status: broker decision core, signed-grant primitives, and Linux IPC primitives implemented. Not yet wired to a daemon, isolated executor, or Agent process launcher.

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

Next: implement a broker daemon that accepts only the dedicated Agent UID, an executor-only socket that accepts only broker UID, and a fixed request schema. The broker must approve the canonical request and forward the signed envelope directly to the executor. The executor must independently verify and consume the envelope before launching the exact argv in the granted project. The Agent must never receive the signed token or have a direct subprocess fallback in isolated mode.
