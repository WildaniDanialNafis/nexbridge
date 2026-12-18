# Landlock Filesystem Boundary

**Status:** Wired into Broker-approved package-script lifecycle and one-shot command execution. CI coverage exists for both paths; real multi-UID Ubuntu host validation remains outstanding.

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
- Explicit runtime directories: read/execute only, limited to system runtime roots such as `/usr`, library paths, and `/etc/ssl/certs`.
- Exact runtime executables: read/execute access is granted to the selected command binary only; its parent directory is not broadly allowlisted.
- Exact runtime configuration files: read-only rules for the dynamic-loader cache and selected standard files (`nsswitch.conf`, `passwd`, `group`, `hosts`, `resolv.conf`, `gai.conf`, `hostname`, and `localtime`) when present. Other `/etc` files—including `/etc/nexbridge` service credentials—are not allowlisted.
- Ancestor directories required to reach the exact snapshot, workspace, and runtime directories receive only `READ_DIR` traversal permission. This allows directory names to be listed in those ancestor hierarchies, but does not grant file-content reads. Consequently, **directory metadata can be visible outside the selected project**. This is not per-project metadata confidentiality.
- All other handled filesystem rights are denied.

Snapshot and workspace paths must be separate, non-overlapping, real directories owned by the current Executor UID. Runtime directory entries must be explicit real directories; runtime file entries must resolve to regular files. Neither kind may overlap the snapshot or workspace. Symlinks are resolved only for trusted runtime allowlist entries.

## Metadata limitation: not a fully immutable snapshot

Landlock does not restrict several metadata operations, including `stat`, `chmod`, `chown`, `setxattr`, `utime`, `fcntl`, and `access`. The current snapshot, workspace stores, and Executor StateDirectory are owned by the Executor UID, so a sandboxed child running under that same UID can change metadata on any such path it can resolve. For example, it can chmod a snapshot file or store ancestor, invalidating a digest or locking the Executor out of its state directory. Landlock still denies content writes/truncation to the snapshot, but metadata changes can cause denial of service and break later snapshot reuse.

Therefore this policy provides **content-write isolation, not complete snapshot immutability or same-UID state-directory integrity**. A production design must make snapshots and Executor state stores owned by a separate trusted UID, or expose snapshots through a genuinely read-only mount/volume, while commands run under a distinct execution UID. This module does not provision those identities or mounts. Do not describe an Executor-owned snapshot as immutable or the state directory as tamper-resistant until that additional boundary is implemented and tested.

## Process requirements

`apply_landlock` restricts the calling thread and its future descendants. It refuses multi-threaded callers. The package-script path now starts a fresh single-threaded `nexbridge_agent.landlock_launcher` process with `close_fds=True`, changes into the per-process writable workspace, applies Landlock, and then calls `execvpe` with the exact approved package-manager argv. The launcher inherits only stdin/stdout/stderr; the source project is not passed as a working directory or inherited project file descriptor.

Before launch, the Executor:
1. Uses the race-checked snapshot scanner to copy the granted project into a content-addressed snapshot store.
2. Rechecks that the snapshot's exact `package.json` bytes match the owner-approved command fingerprint.
3. Copies the snapshot into a fresh per-process workspace. Package scripts run only from this workspace; package-manager caches and temporary files are placed inside it.
4. Gives the launcher explicit runtime directories, the read-only snapshot, and the writable workspace. Any unsupported kernel, ABI, path, or syscall failure prevents `exec`.

For package-script lifecycle processes, the original project tree is not granted to the child. The Executor creates a content-addressed snapshot, checks the snapshot manifest against the owner-approved fingerprint, copies it into a per-process writable workspace, and launches the package manager from that workspace. The snapshot receives read/execute-only Landlock rights; the workspace receives the bounded writable rights described above. Output, timeout, and process-group supervision remain active. The package process operates on the copied workspace; changes it makes are not written back to the original project, and it does not see later source edits.

For one-shot `command_console`, `bash_script`, and `git_*` operations, the selected project itself is the writable Landlock workspace. A private empty sentinel directory is the read-only snapshot rule. The command can modify the selected project as intended, but cannot read or write sibling projects, the user's home, or other non-allowlisted paths. `HOME`, `TMPDIR`, and cache variables point into the selected project so common tools do not need unrestricted `/tmp` access; temporary/cache artifacts may remain in the project. Commands requiring an executable outside the configured runtime roots fail closed.

Before `exec`, the launcher installs an architecture-checked seccomp filter that denies `setpgid` and `setsid`; descendants inherit the filter and cannot detach from the supervised process group. The Executor systemd unit also sets `RestrictNamespaces=yes`. The supervisor kills remaining group members before deleting per-process workspaces or one-shot sentinels.

The snapshot digest is currently returned as process metadata, but the signed owner grant still binds the exact package manifest and argv, not the entire project snapshot digest. The full snapshot content is captured race-safely at launch, but binding the full digest into the approval protocol remains follow-up work.

## Not yet provided

- No per-project execution UID or trusted snapshot-owner UID/read-only mount; the Executor and its child currently share one UID.
- No full snapshot digest binding in the signed owner grant.
- No network isolation, credential isolation, or remote Git destination binding.
- No workspace storage quota or package-process writeback/export policy.

Production remains **NO-GO** until snapshot digests are bound into owner grants, per-project execution/snapshot identities or a read-only mount are provisioned, workspace quotas and writeback semantics are defined, network/credential isolation is addressed, and adversarial Ubuntu multi-UID tests pass.
