# NexBridge Production Readiness — Evidence and Release Gate

**Current release decision: NO-GO.** This document is an evidence register, not a declaration that NexBridge is production-safe.

## Verified repository implementation

The following controls are implemented in the current stacked security branch and covered by CI/unit tests where noted:

- Production Agent execution routes through the owner Broker and dedicated Executor; the Agent does not receive grant tokens and has no direct-subprocess fallback in production mode.
- Broker and Executor use distinct service identities in runtime validation, Ed25519-signed one-time grants, peer-UID checks, and an Executor instance ID refreshed on each service start.
- Signed grant schema v2 binds request ID, canonical project path, operation, argv/cwd digest, full project snapshot SHA-256, Executor instance ID, nonce, and expiry.
- Broker computes and displays the full snapshot digest before approval. Executor recomputes the source digest, consumes the grant, copies the tree with descriptor-relative no-follow operations, hashes the bytes actually copied, and refuses any mismatch.
- Snapshot scanner rejects escaping/dangling/absolute symlinks, special files, path races, changed file/directory metadata, and configured depth/count/path/file/tree limits. Hardlinks are copied as independent files.
- One-shot and managed package-script execution use a common fresh launcher. It requires Landlock ABI 6+, gives read-only access to the approved snapshot and write access only to the execution workspace, scopes signals/abstract sockets, sets no_new_privs, and installs an inherited seccomp filter denying socket and process-introspection syscalls.
- Executor systemd template uses read-only project paths, private snapshot/workspace state directories, private networking, AF_UNIX-only service sockets, and namespace restrictions.
- Source projects are read-only to Agent, Broker, and Executor. Broker/Executor validate read access and non-writability across all project entries.
- Workspaces are per-execution and never automatically written back to source. One-shot workspaces are deleted after completion; managed workspaces are deleted after stop/exit. Responses include snapshot digest and workspace ID.
- Git remote mutations (fetch/pull/push) and local mutations (stage/commit/checkout) are intentionally disabled in hardened Executor mode until destination-bound egress/credentials and explicit owner-approved workspace export/apply exist.
- CI dependency installation currently reports four moderate npm advisories.

The implementation is not yet installed or validated on a real host. PR #26 CI is necessary evidence, not host-isolation proof.

## Release-blocking requirements

A production release MUST remain blocked until every requirement below has reproducible evidence.

| Gate | Required implementation and evidence | Current state |
|---|---|---|
| Agent identity | Dedicated non-login UID; no owner home, SSH, cloud, or browser credentials; real service-level filesystem restrictions | PARTIAL — templates/runtime checks only |
| Owner Broker | Owner-session TTY approval; kernel peer UID verification; private IPC lifecycle; protected socket availability | PARTIAL — fixed abstract socket pre-bind DoS remains |
| Executor identity | Dedicated non-login UID; no signing key; read-only source mount; private snapshot/workspace roots | PARTIAL — templates/runtime checks only |
| Project isolation | Per-execution Landlock file-content/write isolation; metadata confidentiality decision; multi-UID adversarial proof | PARTIAL — CI integration tests only; metadata visibility remains |
| Snapshot integrity | Full-tree approval digest, race-resistant copy, immutable content-addressed snapshot, workspace isolation, failure injection | PARTIAL — code/tests implemented; host verification pending |
| All execution paths | Package scripts, Bash, terminal, Git read operations, process start/read/stop/restart use Broker→Executor and common launcher | PARTIAL — hardened path implemented; no host proof; Git mutations disabled |
| Network isolation | No user-command sockets/network; private network namespace and inherited seccomp behavior verified on host | PARTIAL — unit template and CI tests; real host proof pending |
| Workspace lifecycle | Bounded snapshot retention, workspace cleanup, crash/restart recovery, explicit export/apply semantics | PARTIAL — cleanup implemented; export/apply absent |
| Approval integrity | Owner sees exact argv/script and full snapshot digest; stale/tampered/replayed/expired/wrong-instance grants rejected | PARTIAL — implementation/tests; host tests pending |
| Audit | Tamper-evident local and remote records; audit failure blocks mutations; retention/rotation and operational access documented | BLOCKED |
| Key lifecycle | Root provisioning, private-key protection, rotation/revocation, recovery and compromise response | BLOCKED |
| Git remote | Remote URL/config binding, destination allowlist, credential broker and constrained egress | BLOCKED — network mutations intentionally disabled |
| Host integration | Real Ubuntu multi-UID tests for file access, sockets, mount namespace, Landlock ABI, cgroups, TTY, restart and cleanup | BLOCKED |
| Deployment | Environment/secret review, least-privilege Cloudflare bindings, rollback, backup/restore, monitoring and incident procedure | BLOCKED |
| Independent review | Threat-model review and penetration test of the final integrated build | BLOCKED |
| Dependencies | Assess/remediate or explicitly accept all four moderate npm advisories with evidence | BLOCKED |

## Required adversarial acceptance tests

1. A compromised Agent cannot read owner home files, SSH keys, cloud credentials, or ungranted project contents.
2. Agent cannot connect to Executor IPC directly or impersonate the Broker; fixed-socket pre-bind denial-of-service is eliminated.
3. A request without owner approval cannot start, mutate, restart, or stop a process.
4. Changing argv, cwd, project, package script body, any project file, or a symlink after approval invalidates the grant or causes snapshot-copy failure.
5. Expired, replayed, wrong-instance, revoked, malformed, or old-version grants are rejected.
6. Broker, Executor, audit, or grant-key provisioning failure never falls back to Agent-side or unsandboxed subprocess execution.
7. A child process and all descendants can read only the approved snapshot/runtime files, write only its workspace, cannot read source/sibling project content, cannot modify the snapshot, cannot signal outside its execution domain, and cannot create/connect sockets.
8. Unsupported Landlock ABI, failed syscall, invalid service mount, unexpected file type, workspace cleanup failure, or snapshot mismatch prevents command launch or marks execution failed.
9. Process output and resource use remain bounded; shutdown and timeout kill the complete process group and remove the workspace.
10. Tests run under the actual distinct Linux UIDs and systemd policy, not merely mocked credentials or the developer's desktop UID.

## Evidence policy

- CI success is necessary but does not prove Linux UID/filesystem isolation.
- Unit tests do not substitute for host integration tests.
- A passing sandbox test under the same Executor UID does not prove root provisioning, ACLs, cgroups, or service socket availability are correct.
- Do not merge the production gate away, enable remote Agent execution, or deploy production while any release-blocking gate remains open.
- A GO decision requires exact commit SHA, CI logs, Ubuntu/kernel/Landlock ABI, service UID/GID and mount evidence, adversarial test logs, reviewer sign-off, and explicit residual-risk acceptance.

## Next implementation sequence

1. Complete protected filesystem socket or socket-activation design to remove fixed abstract socket pre-bind denial-of-service.
2. Build and review root-owned provisioning for distinct Agent, Broker, and Executor UIDs/groups, protected config, Ed25519 key generation/rotation, project ACLs, and systemd installation.
3. Run adversarial multi-UID Ubuntu integration tests against the actual service templates, Landlock ABI 6+, source mounts, state directories, socket peers, process groups, and failure cases.
4. Decide whether Landlock metadata visibility is acceptable or whether per-project UID/mount namespaces are required.
5. Implement tamper-evident audit persistence and key lifecycle/revocation.
6. Design destination-bound Git egress/credential mediation and an owner-approved workspace export/apply flow before re-enabling Git mutations.
7. Assess/remediate four moderate npm advisories.
8. Complete independent security review and production deployment/rollback review.
9. Only then reconsider the production fail-closed gate.

**Do not install, merge, deploy, or declare production GO based on CI alone.**
