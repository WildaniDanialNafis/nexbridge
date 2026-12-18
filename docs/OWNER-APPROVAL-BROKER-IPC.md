# Owner Approval Broker and Executor IPC

**Status: implementation is present on draft PR #26; not installed, not host-validated, and not production-ready. Production remains NO-GO.**

The production execution architecture routes Agent requests through the owner Broker and the dedicated Executor. Both one-shot commands and managed package-script processes are intended to use the same immutable-snapshot and Landlock launcher. PR #26 implements the code path and CI tests; it does not provision or modify a real Ubuntu host.

## Runtime entrypoints and identities

- `service_runtime.py` parses strict non-shell runtime configuration and loads protected key files using no-follow file access and metadata checks.
- `executor_main.py` runs as the dedicated Executor UID, loads only the Ed25519 public key, generates a fresh in-memory 256-bit instance ID on every start, creates private snapshot/workspace stores, removes orphaned workspaces and partial snapshots, and serves only the authenticated Broker UID.
- `broker_main.py` runs in the foreground as the dedicated Broker UID, loads the Broker-only Ed25519 private key, authenticates the Executor UID, obtains the current Executor instance ID, and retains the owner's controlling TTY. Restart the foreground Broker after every Executor restart.
- The Agent is a separate UID and must not belong to the Broker/Executor shared group. Agent may traverse project directories and read package manifests; Broker and Executor need read access to every granted project entry to compute and verify the full-tree snapshot digest.
- Source project directories and every regular project file must be read-only to Agent, Broker, and Executor service identities. The Executor does not write to source projects.
- Executor snapshot and workspace stores are private state directories owned by the Executor UID, mode 0700: `/var/lib/nexbridge-snapshots` and `/var/lib/nexbridge-workspaces`.

These are templates and entrypoints only. There is no root installer, user/group creation, project ACL grant/revoke workflow, key generation/rotation workflow, environment-file installation, or systemd enablement. Do not install or enable these templates yet.

## Approval protocol and snapshot integrity

- `approval_protocol.py` uses version-2 signed grants. A grant binds request ID, canonical project path, operation, argv/cwd digest, full project snapshot SHA-256, Executor instance ID, nonce, and expiry.
- The snapshot digest uses a versioned domain separator and deterministic directory ordering. It binds paths, file types, normalized permissions, sizes, symlink targets, and file bytes.
- Broker computes the digest before presenting the owner prompt. The full digest is shown to the owner and signed into the grant. Agent cannot choose or override it.
- Executor independently recomputes the project digest, consumes the one-time grant, copies the project using descriptor-relative no-follow operations, hashes the bytes actually copied, and requires an exact digest match before launch.
- The scanner rejects escaping/dangling/absolute symlinks, special files, path races, changing file/directory metadata, invalid paths, excessive depth/count/path/file/tree size, and partial publication. Hardlinks are copied as independent files.
- Snapshots are content-addressed. Each execution gets a separate writable workspace. Workspace changes are never copied back automatically to the source project.
- One-shot workspaces are removed after completion. Managed workspaces are removed after process exit/stop. Snapshot retention is bounded; stale staging directories and orphaned workspaces are cleaned at Executor startup.

## Execution sandbox

- Both one-shot `command_console`/`bash_script` and managed package-script processes use `sandbox_launcher.py`. The Executor process table rejects direct user-command argv that does not use this launcher.
- The launcher requires Landlock ABI 6 or newer. It grants read/execute access to the approved immutable snapshot, read/write access only to that execution's workspace, and narrowly selected runtime paths. It fails closed if Landlock setup or enforcement fails.
- The launcher sets `PR_SET_NO_NEW_PRIVS`, scopes signals and abstract Unix sockets to the execution domain, and installs an inherited seccomp filter that denies socket and process-introspection syscalls. The Executor systemd template also uses `PrivateNetwork=yes`, `RestrictAddressFamilies=AF_UNIX`, and `RestrictNamespaces=yes`.
- The Executor unit mounts the source project tree read-only and may write only to the dedicated snapshot/workspace state directories. It retains strict systemd filesystem, device, process, capability, and cgroup restrictions.
- Landlock does not fully hide filesystem metadata such as every possible stat/permission query. The current guarantee is file-content and write isolation for sandboxed children, not complete metadata confidentiality.
- The current sandbox denies socket creation/connectivity. Commands that require network access, local IPC sockets, or a listening development server are not supported in this hardened Executor mode.

## Git and workspace semantics

- Read-only Git inspection may run against the approved snapshot workspace.
- Fetch/Pull/Push are disabled: the Executor has no network access and no destination-bound remote credential broker.
- Stage/Commit/Checkout are disabled: those changes would otherwise disappear with the ephemeral workspace. They must remain disabled until a separate owner-approved workspace export/apply flow with conflict detection is implemented.
- One-shot commands return bounded output (120-second maximum and 48 KiB retained output). Managed processes expose bounded, sequence-numbered output and owner-approved stop.
- Responses and Agent process/audit metadata include the snapshot digest and workspace ID. They do not claim that workspace changes were written to the source project.

## IPC and service templates

- Broker and Executor IPC currently use fixed abstract Unix socket names with Linux `SO_PEERCRED` UID checks. Peer checks prevent spoofing, but do not prevent an unprivileged local user from pre-binding a fixed abstract name and causing denial of service. This remains a production blocker.
- `packaging/systemd/nexbridge-agent.service` and `nexbridge-executor.service` are hardened templates. The Executor template includes private snapshot/workspace state directories, read-only source paths, private networking, AF_UNIX-only service sockets, and namespace restrictions.
- `scripts/run-broker-console.sh` starts the foreground Broker while retaining the owner's terminal.
- Runtime config examples are in `agent/runtime.env.example` and `agent/agent-service.env.example`.

## Validation and remaining production blockers

PR #26 adds unit and Linux integration tests for snapshot determinism, source races, symlink escape, special files, workspace isolation, snapshot read-only behavior, socket denial, signed snapshot binding, and managed/one-shot execution routing. GitHub CI is necessary but cannot prove real host UID, ACL, mount namespace, cgroup, TTY, kernel, or systemd behavior.

Production remains **NO-GO** until all of the following are evidenced:

1. Root-owned provisioning creates the non-login Agent/Broker/Executor identities, groups, exact ACLs, protected config, Ed25519 keypair, and systemd units with rollback and key rotation.
2. Fixed abstract IPC socket pre-bind denial-of-service is removed, preferably with protected filesystem sockets or authenticated socket activation.
3. Adversarial multi-UID Ubuntu tests prove the actual service identities, source read-only mounts, snapshot/workspace ownership, peer-UID rejection, Landlock ABI enforcement, signal/process isolation, and cgroup cleanup.
4. Metadata confidentiality requirements are decided. If metadata leakage is unacceptable, add per-project UIDs or mount namespaces and test them.
5. Audit persistence becomes tamper-evident and key lifecycle/rotation is operational.
6. Remote Git is redesigned around destination-bound remote configuration, controlled credentials, and constrained egress. It remains disabled meanwhile.
7. An explicit owner-approved workspace export/apply workflow is designed before re-enabling Git mutations or promising generated files persist.
8. Independent security review and production deployment validation pass.
9. The four moderate npm dependency advisories reported by CI are assessed and remediated or explicitly accepted with evidence.

Do not install services, change host permissions, merge, deploy, or declare production GO based only on CI.