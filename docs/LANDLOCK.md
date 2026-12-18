# Landlock Filesystem Boundary

**Status:** Implemented as a standalone policy function; not wired into a process launcher or Executor runtime yet.

## Supported kernel interface

The module queries the Landlock ABI at runtime with `LANDLOCK_CREATE_RULESET_VERSION`. It requires ABI v3 or later and currently reviews ABI versions through v11. Unsupported, disabled, unreviewed, or unknown architectures fail closed.

The policy handles every filesystem access right known through the reported ABI:

- ABI v1: execute, read/write file, read directory, remove, and create rights.
- ABI v2: `REFER`.
- ABI v3: `TRUNCATE`.
- ABI v5: `IOCTL_DEV`.
- ABI v9: `RESOLVE_UNIX`.

The policy does not grant device ioctl or external Unix-socket resolution. It does not handle TCP/UDP rights; **network access is not isolated by this filesystem-only module**.

## Path policy

- Snapshot: read files, list directories, and execute files. No write, truncate, remove, create, or reparent rights.
- Writable workspace: read/write/execute; create regular files, directories, sockets, FIFOs, and symlinks; remove entries; truncate; and reparent entries within the allowed workspace hierarchy. Character/block device creation is not granted.
- Explicit runtime directories: read/execute only.
- Ancestor directories required to reach the exact snapshot, workspace, and runtime directories receive only `READ_DIR` traversal permission. This allows directory names to be listed in those ancestor hierarchies, but does not grant file-content reads. Consequently, **directory metadata can be visible outside the selected project**. This is not per-project metadata confidentiality.
- All other handled filesystem rights are denied.

Snapshot and workspace paths must be separate, non-overlapping, real directories owned by the current Executor UID. Runtime allowlist entries must be explicit real directories and cannot overlap either path. Symlinks are resolved only for trusted runtime allowlist entries.

## Metadata limitation: not a fully immutable snapshot

Landlock does not restrict several metadata operations, including `stat`, `chmod`, `chown`, `setxattr`, `utime`, `fcntl`, and `access`. The current snapshot copy is owned by the Executor UID, so a sandboxed child running under that same UID can change file or directory metadata (for example, chmod a snapshot file or directory). Landlock still denies content writes/truncation to the snapshot, but metadata changes can invalidate its digest or cause denial of service to later reuse.

Therefore this policy provides **content-write isolation, not complete snapshot immutability**. A production design must make snapshots owned by a separate trusted UID or expose them through a genuinely read-only mount/volume before untrusted commands run. This module does not provision such an identity or mount. Do not describe an Executor-owned snapshot as immutable until that additional boundary is implemented and tested.

## Process requirements

`apply_landlock` restricts the calling thread and its future descendants. It refuses multi-threaded callers. The production integration must run it inside a fresh single-threaded launcher process created with `close_fds=True`, with no inherited project file descriptors. If `PR_SET_NO_NEW_PRIVS` or any Landlock syscall fails, the launcher must terminate and must never execute the requested command.

The module does not itself spawn or execute commands. A future launcher must apply the policy and then `exec` the requested argv directly, preserving bounded output, timeout, and process-group controls.

## Not yet provided

- No Agent/Broker approval integration or signed snapshot digest claim.
- No Executor-side snapshot creation/verification integration.
- No process launcher or command-route migration.
- No per-project UID, read-only mount, or metadata isolation.
- No network isolation, credential isolation, or remote Git destination binding.
- No workspace cleanup/quota policy or writeback/export behavior.

Production remains **NO-GO** until the launcher is integrated into every user-controlled execution path and adversarial Ubuntu multi-UID tests pass.
