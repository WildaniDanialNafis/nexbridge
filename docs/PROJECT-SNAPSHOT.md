# Project Snapshot Format v1

**Status:** Implemented as an isolated library; not wired into Broker or Executor launch yet.

## Purpose

`nexbridge_agent.project_snapshot` creates a deterministic, content-addressed copy of a project tree. The Broker approval flow and Executor launch path must be integrated in a later change; this module alone does not provide execution isolation.

## Digest format

The SHA-256 input starts with the domain separator:

`NEXBRIDGE-PROJECT-SNAPSHOT\0v1\0`

Each directory and regular file is encoded in deterministic raw-filesystem-name-byte order. A record contains:

1. A 32-bit big-endian relative-path byte length.
2. The relative path bytes (components separated by `/`).
3. One record type byte (`D` for directory, `F` for regular file).
4. A 32-bit big-endian normalized permission mode.
5. A 64-bit big-endian file size (zero for directories).
6. For regular files, the exact file bytes read and copied.

The root directory is represented by an empty relative path. Permission modes retain only the ordinary 0777 bits; setuid, setgid, and sticky bits are excluded. The digest is independent of directory enumeration order.

## Safe-copy rules

- Source and snapshot-store paths must be absolute, non-root paths with no symlinked path components.
- Traversal is descriptor-relative and uses `O_NOFOLLOW`, `O_DIRECTORY`, and `O_PATH`; unsupported systems fail closed.
- Regular files are pinned with `O_PATH` before opening their content through `/proc/self/fd`, preventing a path replacement from redirecting the read to a different inode.
- File device/inode/type/size/mtime/ctime metadata is checked before and after reading.
- Directory metadata and sorted entry names are checked before and after traversal.
- The digest is updated from the exact chunks written into the temporary snapshot.
- Hardlinked source files are copied as independent regular files. Reused published snapshots must have Executor-owned entries and no hardlink aliases.
- Symbolic links and all special files (FIFOs, sockets, block devices, character devices) are rejected in v1. This is intentionally stricter than supporting safe internal relative symlinks; projects must replace symlink entries before this module can snapshot them.
- File size, total bytes, entry count, directory depth, and relative path length are bounded by `SnapshotLimits`.

## Publication

The snapshot store must be owned by the current Executor UID and have mode 0700. A temporary tree is built inside that store, verified against an optional owner-approved digest, flushed, and atomically renamed to its lowercase SHA-256 digest. An existing digest path is reused only after a full digest verification and checks for Executor ownership and single-link regular files.

The module does not automatically delete old snapshots. A bounded, race-safe garbage collector and disk quota policy must be added before production use.

## Security boundary not provided by this module

This module does not itself make the published snapshot immutable against the Executor UID. The later Landlock launcher must grant read-only access to the exact snapshot path and must not grant write rights to it. The module does not create a writable workspace, route commands through a sandbox, isolate projects from one another at runtime, or decide whether workspace output is copied back to the source tree.

No production command should call this module until the owner-approved digest is bound into the signed grant and Executor verifies it after grant consumption.
