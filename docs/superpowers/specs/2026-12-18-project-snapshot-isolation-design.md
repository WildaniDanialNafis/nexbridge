# Per-project Snapshot Isolation — Design

**Status:** Draft design; implementation intentionally not started  
**Date:** 2026-12-18  
**Parent milestone:** Broker/Executor runtime entrypoints (PR #22)

## 1. Problem statement

The current production boundary authenticates Agent → Broker → Executor and verifies owner grants with Ed25519. However, the Executor still runs every granted project under one Unix UID.

Two execution paths currently launch user-controlled code:

- Managed package scripts through ExecutorProcessController → ExecutorProcessTable.
- One-shot terminal, Bash, and Git commands through ExecutorRequestHandler.handle.

Both paths currently use subprocess.Popen with the Executor UID and the source project directory as cwd. The Executor service can read/write the configured project root. A package script in one project can therefore access sibling projects and modify the original source tree while running. The current package-script approval digest binds the command and package.json, not the complete project tree.

This milestone must close both gaps. Sandboxing only managed package scripts is insufficient: every one-shot and long-running command must use the same execution boundary.

## 2. Security goals

1. A command approved for project A cannot read or modify the contents of project B.
2. The command executes only against the exact project content whose digest was shown to and approved by the owner.
3. Changes made by a command cannot mutate the source project implicitly.
4. The same sandbox is mandatory for package scripts, terminal one-shots, Bash, Git, restart, and future command execution routes.
5. A missing kernel feature, invalid snapshot, unsupported file type, race, or sandbox setup failure stops execution. There is no direct-subprocess fallback.
6. Existing owner approval, Broker/Executor peer-UID authentication, Ed25519 signing, request binding, replay protection, output limits, and process shutdown semantics remain intact.

## 3. Recommended execution model

Use a content-addressed read-only snapshot plus a per-execution writable workspace.

- Broker computes a canonical project-tree digest before showing the owner prompt.
- The digest is displayed in the owner prompt and included in the signed approval request.
- After receiving the signed grant, Executor copies the project tree into an Executor-owned snapshot using descriptor-relative, no-follow file operations. It computes the digest from the bytes actually copied and requires an exact match with the approved digest.
- Executor stores the verified snapshot under a content-addressed path. Before untrusted code runs, the snapshot must be owned by a trusted UID distinct from the execution UID (with read/traverse-only DAC permissions), or exposed through a genuinely read-only mount. Landlock additionally denies content writes. An Executor-owned snapshot is not immutable against a child running under the same UID because chmod and other metadata operations are not mediated by Landlock.
- Executor creates a separate writable workspace from that snapshot. The user command runs in this workspace, never in the source project directory.
- A sandbox launcher applies Landlock restrictions and then execs the requested command. The restriction is inherited by every descendant process.
- One-shot workspaces are retained only long enough to produce the bounded response and are then cleaned. Managed-process workspaces remain until the process exits/stops, then are cleaned according to a bounded retention policy.
- The source project remains unchanged. Changes made in the workspace are not automatically copied back. A separate, explicitly approved export/apply workflow is a later product feature.

This model deliberately prefers a safe, reproducible execution copy over transparent in-place mutation. It changes current behavior: local Git commits and generated files remain in the NexBridge workspace unless an explicit export/apply workflow is added. Remote Git operations such as push still affect the configured remote.

### Why not execute directly in the source tree?

A digest check immediately before Popen does not close the time-of-check/time-of-use window: a file can change after verification but before or during the child process opening it. An immutable execution copy makes the approved bytes stable for the entire run.

### Why not only use Landlock on the source tree?

Landlock can restrict file-content access to a directory hierarchy, but it does not itself create a stable point-in-time copy. The source can still be changed concurrently by an editor or another process. It also does not mediate every metadata operation, including stat, chmod, chown, setxattr, utime, fcntl, and access. Snapshotting and Landlock solve different parts of the problem and must be combined.

## 4. Snapshot format and safe-copy requirements

A shared module must implement the same canonical scanner for Broker digesting and Executor snapshot creation.

### Included content

- All regular files and directories beneath the selected project root, including .git, package manifests, lockfiles, source, and project-local configuration.
- Relative symlinks only when their resolved target remains inside the project root. Symlink targets are included in the canonical digest.
- File type, normalized permission bits (read/write/execute; setuid/setgid/sticky bits removed), relative path, file size, and file bytes.
- Directory entries are sorted by raw filesystem name bytes before hashing.

### Rejected content

- Absolute symlinks and symlinks escaping the project root.
- Sockets, FIFOs, block devices, character devices, and other special files.
- Paths containing invalid traversal components.
- Files with unsafe path races, unreadable content, or inconsistent metadata.
- Files exceeding configured per-file limits, and trees exceeding file-count, depth, path-length, or total-byte limits.

Hardlinks are copied as independent regular files; the snapshot must not preserve links to source or sibling-project inodes.

### Race handling

- Traverse directories through open directory descriptors.
- Open entries relative to their parent descriptor with O_NOFOLLOW; use O_DIRECTORY for directories.
- Use fstat on opened descriptors; require regular files/directories and verify inode/device/size/mtime/ctime metadata before and after reading.
- Hash the exact bytes written into the snapshot, not a second read of the source.
- Re-enumerate or otherwise validate directory state so additions/removals during traversal cannot silently change the copied tree.
- Compare the final copied-tree digest with the Broker-approved digest. A mismatch discards the temporary snapshot and stops execution.
- Publish the snapshot atomically under its content digest. Never execute from a partially copied directory.

The exact file-count, depth, per-file, total-size, and retention limits must be constants with tests and documented defaults. Initial limits should be conservative and configurable only by trusted root-owned runtime configuration.

## 5. Landlock execution policy

The launcher must query the Landlock ABI at runtime using LANDLOCK_CREATE_RULESET_VERSION; do not infer support from uname alone.

Require ABI v3 or later for the initial policy because it provides both LANDLOCK_ACCESS_FS_REFER and LANDLOCK_ACCESS_FS_TRUNCATE. If the running kernel does not provide the required ABI or any required syscall fails, reject execution. Do not fall back to the current unsandboxed subprocess path.

The launcher should:

1. Start as a fresh process with no inherited project file descriptors.
2. Open only the trusted snapshot, workspace, and explicitly allowed system paths.
3. Create a ruleset handling all ABI-supported filesystem rights needed by the policy.
4. Grant the snapshot read/execute only.
5. Grant the per-run workspace the minimum read/write/create/remove/execute rights required by package managers and user commands.
6. Grant read/execute access to the exact system runtime paths required by the installed Node/Python/Git binaries and their dynamic libraries.
7. Grant narrowly scoped access to resolver/certificate files, /proc, and private device nodes only when required and tested.
8. Set PR_SET_NO_NEW_PRIVS, enforce the ruleset with landlock_restrict_self, close setup descriptors, and execvpe the requested argv without a shell wrapper.
9. Preserve the existing bounded timeout, output capture, process-group shutdown, and systemd cgroup containment.

Do not allow the source project root, snapshot store root, workspace parent, sibling snapshots, or sibling workspaces as broad rules. Add leaf rules for the exact snapshot and workspace only. Do not grant LANDLOCK_ACCESS_FS_REFER on the read-only snapshot. The writable workspace may need rename/link rights internally; test the minimal set.

Landlock restrictions apply to the enforcing thread and its future children. Files/directories opened before enforcement are not subject to those restrictions. The launcher must therefore start with close_fds=True, avoid inherited directory descriptors, and open only approved paths before enforcement.

Landlock does not restrict metadata operations including stat, chmod, chown, setxattr, utime, fcntl, and access. A child running under the same UID as an Executor-owned snapshot can change its mode/metadata and cause denial of service or invalidate its digest, even though Landlock denies file-content writes. Therefore the snapshot owner must be a separate trusted UID, or the snapshot must be exposed through a genuinely read-only mount, before it can be called immutable. The execution workspace should be owned by a dedicated per-project execution UID. This requires a reviewed systemd/root-provisioning design; do not add CAP_SYS_ADMIN or a privileged mount helper to the Executor. Metadata visibility between projects may still remain possible; per-project UIDs and/or mount namespaces are required if metadata confidentiality is also a goal.

References:
- https://docs.kernel.org/userspace-api/landlock.html
- https://docs.kernel.org/6.8/userspace-api/landlock.html

## 6. Apply the same boundary to every execution path

A single ExecutorSandbox/launcher API must be used by:

- ExecutorProcessController.start and restart.
- ExecutorRequestHandler one-shot command_console.
- bash_script.
- Every git_* operation, including read-only status if Git may execute configured helpers/filters.
- Any future process or command operation.

There must be no remaining direct subprocess.Popen or subprocess.run path for user-controlled argv outside the sandbox launcher. The launcher itself is the only trusted subprocess boundary and must be covered by adversarial tests.

Read/list/stop process RPCs do not create a new snapshot. Stop must still target only the process record bound to the approved project and workspace.

## 7. Approval protocol changes

Extend ApprovalRequest and the signed grant claims with a canonical project_snapshot_sha256 (or an equivalent versioned snapshot identity).

- Broker computes the digest before displaying the prompt.
- Owner prompt shows the full digest and clearly identifies the snapshot as the exact content to be executed.
- Broker signs the digest together with request ID, project path, operation, argv digest, issue time, expiry, and Executor instance ID.
- Agent never supplies or overrides the digest.
- Executor independently creates the snapshot and compares its digest with the signed value before launch.
- A mismatch fails closed. The grant remains consumed; the owner must approve a new request.
- Stop/read/list operations remain bound to the process record and do not require a fresh project snapshot.

The snapshot format needs an explicit version in the digest domain separator so future format changes cannot silently reinterpret old approvals.

## 8. Workspace and product behavior

The recommended first implementation uses per-execution workspaces and does not write changes back to the source project automatically.

This is a deliberate behavior change and must be visible in API metadata and documentation:

- Report the approved snapshot digest and workspace ID in process/one-shot results and audit events.
- Do not claim that generated files or local Git metadata were written to the original project.
- Preserve the workspace only for the lifetime/retention required by the process and output workflow.
- A future explicit export/apply feature must use a separate owner-approved operation with conflict detection; it is not part of this milestone.

If preserving in-place writes is a hard product requirement, the alternative is a persistent managed workspace that becomes the canonical project path, with explicit import/sync semantics for external edits. Do not silently copy workspace changes back to the original tree.

## 9. Systemd and filesystem layout

The Executor unit must see the source project tree as read-only. It may write only to dedicated snapshot and workspace roots, plus narrowly scoped caches/runtime state.

- ReadOnlyPaths: application code, config, and source projects.
- ReadWritePaths: snapshot store, per-run workspaces, and bounded cache roots.
- Keep ProtectSystem=strict, ProtectHome=yes, PrivateTmp=yes, PrivateDevices=yes, ProtectProc=invisible, ProcSubset=pid, NoNewPrivileges=yes, ProtectControlGroups=yes, and empty capability sets.
- Do not add CAP_SYS_ADMIN, CAP_SYS_PTRACE, or a privileged mount helper to the Executor.
- Apply filesystem quotas/size limits or bounded cleanup so an approved command cannot exhaust the host disk.

## 10. Required adversarial validation

### Snapshot tests

- Source file changes between Broker digest and Executor copy → digest mismatch, no launch.
- File changes during copy → either stable copied bytes match the approved digest or copy fails.
- Symlink escape, absolute symlink, special file, path traversal, hardlink alias, excessive depth/count/size → reject.
- Concurrent add/remove/rename during traversal → no unapproved file enters the published snapshot.
- Partial snapshot never becomes visible under the final content-addressed name.
- Snapshot content cannot be modified by a sandboxed child, including attempts using chmod, truncate, hardlink, rename, and symlink operations.

### Landlock tests

- Child can read/execute approved snapshot and system runtime files.
- Child can write only its workspace.
- Child cannot read or write sibling projects, source project, sibling snapshots, or sibling workspaces.
- Child cannot escape through relative/absolute symlinks, .., /proc/self/fd, or hardlink/rename tricks.
- Child and grandchildren inherit restrictions.
- Missing Landlock, ABI < 3, unsupported rights, or syscall failure → no command launch.
- Metadata leakage is explicitly measured and documented; no claim of complete metadata isolation.

### End-to-end tests

- Run the same adversarial payload through package script, terminal, Bash, Git, and managed process RPC.
- Confirm all paths use the same snapshot digest and launcher.
- Confirm one-shot timeout/output bounds and managed stop/restart still work.
- Confirm Executor restart invalidates prior grants and no workspace from another project is reused.
- Run real multi-UID tests on supported Ubuntu kernels and inspect the actual systemd unit/cgroup boundaries.

## 11. Explicit non-goals and blockers

This design does not yet provide network isolation, remote Git destination binding, per-project Unix UIDs, immutable audit storage, key rotation, or independent security review. These remain separate production blockers.

**Production remains NO-GO** until the snapshot/launcher implementation, adversarial Ubuntu tests, and independent review are complete.
