# NexBridge Production Readiness — Evidence and Release Gate

## Historical baseline notice

This document records an earlier production-readiness baseline. Its
implementation-state statements and proposed implementation sequence predate
the Project Store publication, durable journal, and recovery work in PR #99.
Do not use those historical statements as a description of the current
codebase. Current implementation status must be established from the exact
candidate SHA, current test evidence, the canonical readiness registry, and
target-host acceptance. This notice does not assert that host acceptance or
Production GO has been achieved.


**Current release decision: NO-GO.** This document is an evidence register, not a declaration that NexBridge is production-safe.

## Verified repository facts

- The Agent defaults to production execution mode and fails closed when its Broker configuration, service UID identity, project root, or explicit project allowlist is missing or invalid.
- In production mode the Agent does not run user commands directly. Package-script lifecycle, terminal, Bash, and Git operations route through the owner Broker and Executor. Development mode retains its local process implementation and is restricted to loopback targets.
- The Agent production project root is explicit and outside owner/service home directories. Project discovery is filtered to the configured project list. Folder creation is disabled in production; the Agent root is intended to be read-only.
- The Agent connects only to the Broker abstract socket and authenticates the Broker peer UID. The Broker authenticates the Agent UID and the Executor peer UID. The Executor authenticates the Broker UID with SO_PEERCRED.
- The owner Broker entrypoint requires an interactive stdin/stdout TTY and an accessible /dev/tty. It is not supplied as a background service.
- The Executor entrypoint validates distinct non-root service UIDs, approval-group membership, explicit project grants, root-owned grant-key file permissions, and an Executor-owned persistent replay database.
- Consumed HMAC grant nonces can be stored in the persistent Executor replay database and remain rejected after an Executor restart.
- Managed Executor process metadata and the bounded output tail are stored in a separate Executor-owned SQLite history database with private directory/file permissions. Interrupted active records are marked failed with an explicit recovery log entry after an Executor restart; this is repository-level implementation and still requires host restart validation.
- Agent and Executor systemd unit templates are provided under deploy/systemd. The Executor unit requires a dedicated user manager; the command launcher applies a transient systemd user-scope sandbox with PrivateUsers, NoNewPrivileges, ProtectSystem, ProtectHome, private temporary/device namespaces, kernel hardening, and project/cache-only writable paths. Protected key/state/socket paths are hidden from command subprocesses.
- The templates and entrypoints are repository code only. No Linux users/groups, ACLs, project mounts, keys, environment files, services, or host permissions have been created or validated by this change.
- Package-script approval fingerprints include the exact package.json bytes, but the source tree is still mutable between approval and package-manager file access. PR #46 now contains a partial bounded snapshot/workspace filesystem primitive with canonical manifests, no-follow traversal, entry/size limits, read-only snapshot trees and content verification. It does not yet detect same-device bind mounts or hand workspace ownership to a distinct Executor UID. It is not a separately isolated service, is not connected to approval grants or Executor execution, and has no publication/recovery implementation. The Executor must not retain source-project access in the replacement model.
- CI success does not establish actual SO_PEERCRED UID separation, systemd user-manager behavior, mount/ACL isolation, or command-sandbox enforcement on the target Ubuntu host.

## Release-blocking requirements

A production release MUST remain blocked until every requirement below has reproducible evidence.

| Gate | Required implementation and evidence | Current state |
|---|---|---|
| Agent identity | Dedicated non-login UID; no owner home, SSH, cloud, or browser credentials; service-level filesystem restrictions | PARTIAL — unit template only; no host account or test |
| Owner Broker | Owner-session TTY approval; kernel peer UID verification; private IPC lifecycle; fail closed if unavailable | PARTIAL — runtime entrypoint exists; no real owner/Agent UID test |
| Executor identity | Dedicated non-login UID/container; no Agent-readable grant key; minimal environment and explicit mounts | PARTIAL — runtime entrypoint, replay DB, and unit template exist; no host validation |
| Project grants and source custody | Explicit grant/revoke workflow; trusted Project Store; no Executor source access; race-resistant snapshot and workspace handoff | BLOCKED — snapshot/workspace primitives are partial; no dedicated service/UID, authenticated IPC, grant binding, grant lifecycle or production Executor integration |
| All execution paths | Package scripts, Bash, terminal, Git, process start/read/stop/restart use Broker→Executor; no direct Agent subprocess fallback | PARTIAL — code paths migrated; live service integration not host-tested |
| Approval integrity | Owner sees exact executable, argv, script content/digest, project and cwd; grant binds all of them, executor instance and expiry; replay/mismatch rejected | PARTIAL — signed grants and persistent Executor nonce storage implemented; no host adversarial proof |
| Long-running processes and publication | Broker-mediated start/read/stop; bounded output; process-group termination; publish once after normal exit/owner stop; generation conflict detection; separate execution/publication status; crash recovery | BLOCKED — process lifecycle exists, but workspace publication and durable publication status/recovery are not implemented |
| Audit | Local and remote append-oriented records; audit failure blocks mutations; retention and operational access documented | PARTIAL — local/remote records exist; cryptographic tamper evidence and key lifecycle remain |
| Network identity | Cloudflare Access enforced for remote dashboard/operator; separate Agent service identity; rate limits and audit verified | PARTIAL — Worker controls exist; account configuration and end-to-end host verification remain |
| Host integration | Real Ubuntu multi-UID tests for file reads/writes, socket peer identity, grant secrecy, service restart, shutdown and failure injection | BLOCKED — not run |
| Deployment | Environment/secret review, least-privilege Cloudflare bindings, rollback, backup/restore, monitoring and incident procedure | BLOCKED |
| Independent review | Threat-model review and penetration test of the final integrated build | BLOCKED |

## Required adversarial acceptance tests

1. A compromised Agent cannot read owner home files, SSH keys, cloud credentials, project source files outside its metadata ACL, or another project.
2. Agent cannot connect to Executor IPC directly or impersonate the Broker.
3. A request without owner approval cannot start, mutate, restart, or stop a process.
4. Changing argv, cwd, project, package script body, snapshot bytes, or project grant after approval invalidates the grant.
5. Expired, replayed, wrong-instance, revoked, or malformed grants are rejected, including after Executor restart.
6. Broker, Executor, audit, or grant-key provisioning failure never falls back to Agent-side subprocess execution.
7. Executor cannot access an ungranted project, including through symlinks, renamed paths, bind-mount changes, or path replacement races.
8. Command sandboxes cannot read the grant key, replay database, service socket/config, owner home, or Agent state; only the selected project and dedicated cache are writable.
9. Process output and resource use remain bounded; process metadata and output survive Executor restart; shutdown and timeout kill the complete process group and transient scope.
10. Tests run under actual distinct Linux UIDs and systemd/container policy, not merely mocked credentials or the developer's desktop UID.

## Evidence policy

- CI success is necessary but does not prove Linux UID/filesystem isolation.
- Unit tests do not substitute for host integration tests.
- A passing sandbox preflight under the same owner UID does not prove the Agent cannot read owner-readable files.
- Templates, environment examples, and mocked peer credentials are not host deployment evidence.
- Do not merge the production gate away, enable remote Agent execution, or deploy production while any release-blocking gate remains open.
- A GO decision requires test logs, exact commit SHA, host configuration evidence, reviewer sign-off, and explicit residual-risk acceptance.

## Next implementation sequence

1. Complete the separately isolated trusted Project Store service and authenticated typed IPC; ensure the Executor has no source-project group membership or source path access.
2. Bind owner approval and signed grants to project ID, snapshot ID, canonical digest and source-generation token; integrate isolated workspaces into every Broker–Executor execution path.
3. Implement bounded workspace storage, owner-managed project grant/revoke and reversible access lifecycle; implement tested atomic publish-after-exit, conflict retention and crash recovery.
4. Run adversarial multi-UID Ubuntu tests for Agent/Broker/Project Store/Executor identities, IPC, key secrecy, snapshot/workspace boundaries, publication conflicts, replay persistence, shutdown, and failure injection.
5. Verify actual systemd service/user-manager behavior, transient-scope cleanup, atomic publication and crash recovery on the target Ubuntu host.
6. Complete Cloudflare/deployment operations review, rollback/restore procedure, monitoring, and independent security review.
7. Only then reconsider the production fail-closed guard.

Until all acceptance criteria are checked with reproducible evidence on the target Ubuntu host, production remains **NO-GO**.
