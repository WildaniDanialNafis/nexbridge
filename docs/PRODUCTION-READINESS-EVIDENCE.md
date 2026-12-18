# NexBridge Production Readiness — Evidence and Release Gate

**Current release decision: NO-GO.** This document is an evidence register, not a declaration that NexBridge is production-safe.

## Verified repository facts

- The Agent defaults `NEXBRIDGE_EXECUTION_MODE` to `production`.
- The startup guard executes before the Agent constructs its `ProcessManager` or opens the relay WebSocket.
- Production mode currently raises unconditionally. There is no environment-variable bypass.
- Development mode is restricted to loopback WebSocket targets.
- The current Agent `ProcessManager` still launches subprocesses itself. The Broker/Executor IPC implementation is not wired into all Agent command paths.
- The Executor process lifecycle controller is not yet exposed through a broker-mediated, grant-checked process protocol.
- Package-script approval fingerprints now include the exact `package.json` bytes, and the Executor recomputes that fingerprint before launch. This narrows the approval-to-execution mutation window but does not eliminate a filesystem race between verification and the package manager reopening the manifest.
- The repository does not yet contain a complete, tested provisioning/lifecycle path for distinct non-login Agent and Executor identities, owner Broker startup, grant-key provisioning, and explicit per-project filesystem permissions.

## Release-blocking requirements

A production release MUST remain blocked until every requirement below has reproducible evidence.

| Gate | Required implementation and evidence | Current state |
|---|---|---|
| Agent identity | Dedicated non-login UID; no owner home, SSH, cloud, or browser credentials; service-level filesystem restrictions | BLOCKED |
| Owner Broker | Owner-session TTY approval; kernel peer UID verification; private IPC lifecycle; fail closed if unavailable | PARTIAL |
| Executor identity | Dedicated non-login UID/container; no Agent-readable grant key; minimal environment and explicit mounts | PARTIAL |
| Project grants | Explicit grant/revoke workflow; per-project isolation; no wildcard Downloads access; symlink and race-resistant path handling | BLOCKED |
| All execution paths | Package scripts, Bash, terminal, Git, process start/read/stop/restart must use Broker→Executor; no direct Agent subprocess fallback | BLOCKED |
| Approval integrity | Owner sees exact executable, argv, script content/digest, project and cwd; grant binds all of them, executor instance and expiry; replay/mismatch rejected | PARTIAL |
| Long-running processes | Broker-mediated start/read/stop; stop requires fresh approval; bounded output, process groups, cleanup and restart semantics | BLOCKED |
| Audit | Local and remote append-oriented records; audit failure blocks mutations; retention and operational access documented | PARTIAL |
| Network identity | Cloudflare Access enforced for remote dashboard/operator; separate Agent service identity; rate limits and audit verified | PARTIAL |
| Host integration | Real Ubuntu multi-UID tests for file reads/writes, socket peer identity, grant secrecy, service restart, shutdown and failure injection | BLOCKED |
| Deployment | Environment/secret review, least-privilege Cloudflare bindings, rollback, backup/restore, monitoring and incident procedure | BLOCKED |
| Independent review | Threat-model review and penetration test of the final integrated build | BLOCKED |

## Required adversarial acceptance tests

1. A compromised Agent cannot read owner home files, SSH keys, cloud credentials, or another project.
2. Agent cannot connect to Executor IPC directly or impersonate the Broker.
3. A request without owner approval cannot start, mutate, restart, or stop a process.
4. Changing argv, cwd, project, package script body, or script file after approval invalidates the grant.
5. Expired, replayed, wrong-instance, revoked, or malformed grants are rejected.
6. Broker, Executor, audit, or grant-key provisioning failure never falls back to Agent-side subprocess execution.
7. Executor cannot access an ungranted project, including through symlinks, renamed paths, or path replacement races.
8. Process output and resource use remain bounded; shutdown and timeout kill the complete process group.
9. Tests run under the actual distinct Linux UIDs and systemd/container policy, not merely mocked credentials or the developer's desktop UID.

## Evidence policy

- CI success is necessary but does not prove Linux UID/filesystem isolation.
- Unit tests do not substitute for host integration tests.
- A passing sandbox preflight under the same owner UID does not prove the Agent cannot read owner-readable files.
- Do not merge the production gate away, enable remote Agent execution, or deploy production while any release-blocking gate remains open.
- A GO decision requires test logs, exact commit SHA, host configuration evidence, reviewer sign-off, and an explicit residual-risk acceptance.

## Next implementation sequence

1. Build and provision distinct Agent, owner Broker, and Executor identities without recursive ownership changes to the user's Downloads directory.
2. Integrate every Agent execution and process-lifecycle route through the Broker/Executor protocol.
3. Bind approvals to package script content and eliminate path TOCTOU windows.
4. Close the remaining package-manifest verification-to-open race with an immutable execution snapshot or equivalent race-resistant mechanism.
5. Add explicit project grant/revoke tooling and per-project confinement.
6. Run adversarial multi-UID Ubuntu integration tests and failure-injection tests.
7. Complete Cloudflare/deployment operations review and independent security review.
8. Only then reconsider the production fail-closed guard.
