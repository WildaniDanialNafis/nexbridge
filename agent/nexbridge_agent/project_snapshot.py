from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
import threading
import secrets
from dataclasses import dataclass
from pathlib import Path

_SNAPSHOT_NAME = re.compile(r"^[a-f0-9]{64}$")
_WORKSPACE_NAME = re.compile(r"^ws_[a-f0-9]{32}$")
_DOMAIN = b"NEXBRIDGE-PROJECT-SNAPSHOT\x00v1\x00"
_MAX_FILES = 100_000
_MAX_DEPTH = 64
_MAX_PATH_BYTES = 4096
_MAX_FILE_BYTES = 512 * 1024 * 1024
_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
_MAX_SNAPSHOTS = 32
_CHUNK_SIZE = 1024 * 1024


class SnapshotError(RuntimeError):
    """A project tree could not be captured without ambiguity or races."""


@dataclass(frozen=True, slots=True)
class PreparedExecution:
    snapshot_sha256: str
    snapshot_path: Path
    workspace_id: str
    workspace_path: Path


def _metadata(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
        stat.S_IMODE(info.st_mode),
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_nlink,
    )


def _mode(info: os.stat_result, *, directory: bool = False) -> int:
    mode = stat.S_IMODE(info.st_mode) & 0o777
    mode |= 0o400
    if directory or mode & 0o111:
        mode |= 0o100
    return mode


def _open_directory(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise SnapshotError("Project/snapshot directory could not be opened without following symlinks.") from exc
    if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise SnapshotError("Snapshot root is not a directory.")
    return descriptor


def _ensure_private_root(path: Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute() or any(part == ".." for part in candidate.parts):
        raise SnapshotError("Snapshot storage path must be absolute and traversal-free.")
    for parent in reversed(candidate.parents):
        if parent == Path("/"):
            continue
        if parent.is_symlink():
            raise SnapshotError("Snapshot storage path contains a symlinked parent.")
    if candidate.is_symlink():
        raise SnapshotError("Snapshot storage root must not be a symlink.")
    candidate.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = candidate.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise SnapshotError("Snapshot storage root must be owned by Executor and have mode 0700.")
    return candidate.resolve(strict=True)


def _validate_name(name: str, relative: bytes) -> bytes:
    if not isinstance(name, str) or name in {"", ".", ".."} or "/" in name or "\x00" in name:
        raise SnapshotError("Project tree contains an invalid path component.")
    encoded = os.fsencode(name)
    path = encoded if not relative else relative + b"/" + encoded
    if len(path) > _MAX_PATH_BYTES:
        raise SnapshotError("Project tree contains a path longer than the configured limit.")
    return path


def _record(digest, kind: bytes, relative: bytes, mode: int, size: int = 0) -> None:
    digest.update(kind)
    digest.update(len(relative).to_bytes(4, "big"))
    digest.update(relative)
    digest.update(mode.to_bytes(4, "big"))
    digest.update(size.to_bytes(8, "big"))


def _directory_names(descriptor: int) -> list[str]:
    try:
        with os.scandir(descriptor) as iterator:
            names = [entry.name for entry in iterator]
    except OSError as exc:
        raise SnapshotError("Project directory changed or could not be enumerated.") from exc
    return sorted(names, key=os.fsencode)


def _safe_write(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise SnapshotError("Snapshot write made no progress.")
        view = view[written:]


def _copy_tree(source: Path, destination: Path | None, *, workspace: bool) -> str:
    source = Path(source)
    if source.is_symlink() or not source.is_absolute():
        raise SnapshotError("Project root must be an absolute, non-symlink directory.")
    source = source.resolve(strict=True)
    if not source.is_dir():
        raise SnapshotError("Project root must be a directory.")
    destination_fd = -1
    if destination is not None:
        destination = Path(destination)
        if destination.exists() or destination.is_symlink():
            raise SnapshotError("Temporary snapshot destination must not already exist.")
        destination.mkdir(mode=0o700, parents=False)
        destination_fd = _open_directory(destination)

    digest = hashlib.sha256()
    digest.update(_DOMAIN)
    counters = {"files": 0, "bytes": 0}
    symlinks: list[str] = []
    source_fd = _open_directory(source)
    try:
        source_root_mode = _mode(os.fstat(source_fd), directory=True)
        _record(digest, b"D", b"", source_root_mode)
        _walk(
            source_fd,
            destination_fd,
            b"",
            digest,
            counters,
            symlinks,
            depth=0,
            copy=destination is not None,
            workspace=workspace,
        )
        if destination is not None:
            os.fchmod(destination_fd, source_root_mode | (0o200 if workspace else 0))
            os.fsync(destination_fd)
        _verify_symlinks(destination, symlinks) if destination is not None else None
        return digest.hexdigest()
    except Exception:
        if destination is not None:
            try:
                os.close(destination_fd)
            except OSError:
                pass
            shutil.rmtree(destination, ignore_errors=True)
            destination_fd = -1
        raise
    finally:
        os.close(source_fd)
        if destination_fd >= 0:
            os.close(destination_fd)


def _walk(
    source_fd: int,
    destination_fd: int,
    parent_relative: bytes,
    digest,
    counters: dict[str, int],
    symlinks: list[str],
    *,
    depth: int,
    copy: bool,
    workspace: bool,
) -> None:
    if depth > _MAX_DEPTH:
        raise SnapshotError("Project tree exceeds the maximum directory depth.")
    before_directory = os.fstat(source_fd)
    names_before = _directory_names(source_fd)
    for name in names_before:
        relative = _validate_name(name, parent_relative)
        info = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
        counters["files"] += 1
        if counters["files"] > _MAX_FILES:
            raise SnapshotError("Project tree exceeds the maximum entry count.")
        mode = _mode(info, directory=stat.S_ISDIR(info.st_mode))
        if stat.S_ISDIR(info.st_mode):
            _record(digest, b"D", relative, mode)
            child_source = os.open(
                name,
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=source_fd,
            )
            try:
                opened = os.fstat(child_source)
                if _metadata(opened) != _metadata(info):
                    raise SnapshotError("Directory changed while the project snapshot was being captured.")
                child_destination = -1
                if copy:
                    os.mkdir(name, 0o700, dir_fd=destination_fd)
                    child_destination = os.open(
                        name,
                        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                        dir_fd=destination_fd,
                    )
                try:
                    _walk(
                        child_source,
                        child_destination,
                        relative,
                        digest,
                        counters,
                        symlinks,
                        depth=depth + 1,
                        copy=copy,
                        workspace=workspace,
                    )
                    after = os.fstat(child_source)
                    if _metadata(after) != _metadata(opened):
                        raise SnapshotError("Directory changed during snapshot traversal.")
                    if copy:
                        target_mode = mode | 0o200 if workspace else mode
                        os.fchmod(child_destination, target_mode)
                finally:
                    if child_destination >= 0:
                        os.close(child_destination)
            finally:
                os.close(child_source)
        elif stat.S_ISREG(info.st_mode):
            if info.st_size < 0 or info.st_size > _MAX_FILE_BYTES:
                raise SnapshotError("Project contains a file larger than the configured limit.")
            counters["bytes"] += info.st_size
            if counters["bytes"] > _MAX_TOTAL_BYTES:
                raise SnapshotError("Project tree exceeds the configured total byte limit.")
            source_file = os.open(
                name,
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=source_fd,
            )
            destination_file = -1
            try:
                opened = os.fstat(source_file)
                if not stat.S_ISREG(opened.st_mode) or _metadata(opened) != _metadata(info):
                    raise SnapshotError("File changed or is not regular during snapshot capture.")
                if copy:
                    destination_file = os.open(
                        name,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                        dir_fd=destination_fd,
                    )
                _record(digest, b"F", relative, mode, info.st_size)
                copied = 0
                while True:
                    chunk = os.read(source_file, _CHUNK_SIZE)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > _MAX_FILE_BYTES or counters["bytes"] - info.st_size + copied > _MAX_TOTAL_BYTES:
                        raise SnapshotError("Project file grew beyond the configured snapshot limit.")
                    digest.update(chunk)
                    if copy:
                        _safe_write(destination_file, chunk)
                after = os.fstat(source_file)
                if copied != info.st_size or _metadata(after) != _metadata(opened):
                    raise SnapshotError("File changed while its snapshot bytes were being read.")
                if copy:
                    target_mode = mode | 0o200 if workspace else mode
                    os.fchmod(destination_file, target_mode)
                    os.fsync(destination_file)
            finally:
                os.close(source_file)
                if destination_file >= 0:
                    os.close(destination_file)
        elif stat.S_ISLNK(info.st_mode):
            try:
                target = os.readlink(name, dir_fd=source_fd)
                after = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
            except OSError as exc:
                raise SnapshotError("Symlink changed while its target was being read.") from exc
            if _metadata(after) != _metadata(info):
                raise SnapshotError("Symlink changed during snapshot capture.")
            if not target or os.path.isabs(target) or "\x00" in target:
                raise SnapshotError("Absolute or empty symlink targets are not allowed in project snapshots.")
            target_bytes = os.fsencode(target)
            _record(digest, b"L", relative, 0o777, len(target_bytes))
            digest.update(target_bytes)
            if copy:
                os.symlink(target, name, dir_fd=destination_fd)
                symlinks.append(os.fsdecode(relative))
        else:
            raise SnapshotError("Project tree contains a socket, FIFO, device, or unsupported special file.")

    after_directory = os.fstat(source_fd)
    names_after = _directory_names(source_fd)
    if names_before != names_after or _metadata(after_directory) != _metadata(before_directory):
        raise SnapshotError("Directory entries changed while the project snapshot was being captured.")


def _verify_symlinks(destination: Path, symlinks: list[str]) -> None:
    root = destination.resolve(strict=True)
    for relative in symlinks:
        link = destination / relative
        try:
            target = link.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise SnapshotError("Project snapshot contains a dangling or cyclic symlink.") from exc
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise SnapshotError("Project snapshot contains a symlink escaping the project root.") from exc


def compute_project_snapshot_sha256(project: Path) -> str:
    """Compute a deterministic, versioned digest without following symlinks."""
    return _copy_tree(Path(project), None, workspace=False)


class ProjectSnapshotStore:
    """Executor-owned content-addressed snapshots and isolated writable workspaces."""

    def __init__(self, *, snapshot_root: Path, workspace_root: Path):
        self.snapshot_root = _ensure_private_root(Path(snapshot_root))
        self.workspace_root = _ensure_private_root(Path(workspace_root))
        if self.snapshot_root == self.workspace_root:
            raise SnapshotError("Snapshot and workspace storage roots must be distinct.")
        self._lock = threading.RLock()

    def cleanup_stale_snapshots(self) -> None:
        with self._lock:
            for child in self.snapshot_root.iterdir():
                info = child.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                    raise SnapshotError("Unexpected entry in the private snapshot root.")
                if child.name.startswith(".snapshot-"):
                    shutil.rmtree(child)
                    continue
                if not _SNAPSHOT_NAME.fullmatch(child.name):
                    raise SnapshotError("Unexpected snapshot name in the private snapshot root.")

    def cleanup_orphan_workspaces(self) -> None:
        with self._lock:
            for child in self.workspace_root.iterdir():
                info = child.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                    raise SnapshotError("Unexpected entry in the private workspace root.")
                if not _WORKSPACE_NAME.fullmatch(child.name):
                    raise SnapshotError("Unexpected workspace name in the private workspace root.")
                shutil.rmtree(child)

    def prepare(self, *, project: Path, expected_sha256: str) -> PreparedExecution:
        if not isinstance(expected_sha256, str) or not _SNAPSHOT_NAME.fullmatch(expected_sha256):
            raise SnapshotError("Owner-approved project snapshot digest is required.")
        with self._lock:
            temporary_snapshot = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=self.snapshot_root))
            shutil.rmtree(temporary_snapshot)
            workspace_temporary: Path | None = None
            try:
                actual = _copy_tree(Path(project), temporary_snapshot, workspace=False)
                if actual != expected_sha256:
                    raise SnapshotError("Project content changed after owner approval; snapshot digest mismatch.")
                final_snapshot = self.snapshot_root / expected_sha256
                if final_snapshot.exists() or final_snapshot.is_symlink():
                    info = final_snapshot.lstat()
                    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                        raise SnapshotError("Existing content-addressed snapshot is not a private directory.")
                    if compute_project_snapshot_sha256(final_snapshot) != expected_sha256:
                        raise SnapshotError("Existing content-addressed snapshot failed integrity verification.")
                    shutil.rmtree(temporary_snapshot)
                else:
                    os.rename(temporary_snapshot, final_snapshot)
                workspace_id = "ws_" + secrets.token_hex(16)
                workspace_path = self.workspace_root / workspace_id
                workspace_temporary = Path(tempfile.mkdtemp(prefix=".workspace-", dir=self.workspace_root))
                shutil.rmtree(workspace_temporary)
                workspace_digest = _copy_tree(final_snapshot, workspace_temporary, workspace=True)
                if workspace_digest != expected_sha256:
                    shutil.rmtree(workspace_temporary, ignore_errors=True)
                    raise SnapshotError("Workspace bytes do not match the owner-approved snapshot.")
                os.rename(workspace_temporary, workspace_path)
                workspace_temporary = None
                for child in (workspace_path / ".tmp", workspace_path / ".cache", workspace_path / ".npm"):
                    child.mkdir(mode=0o700, exist_ok=True)
                self._prune_snapshots(keep=expected_sha256)
                return PreparedExecution(
                    snapshot_sha256=expected_sha256,
                    snapshot_path=final_snapshot,
                    workspace_id=workspace_id,
                    workspace_path=workspace_path,
                )
            except Exception:
                shutil.rmtree(temporary_snapshot, ignore_errors=True)
                if workspace_temporary is not None:
                    shutil.rmtree(workspace_temporary, ignore_errors=True)
                raise

    def _prune_snapshots(self, *, keep: str) -> None:
        entries = []
        for child in self.snapshot_root.iterdir():
            if child.name == keep or not _SNAPSHOT_NAME.fullmatch(child.name):
                continue
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid():
                entries.append((info.st_mtime_ns, child))
        entries.sort()
        for _mtime, path in entries[:max(0, len(entries) - (_MAX_SNAPSHOTS - 1))]:
            shutil.rmtree(path)

    def cleanup_workspace(self, workspace_id: str) -> None:
        if not isinstance(workspace_id, str) or not _WORKSPACE_NAME.fullmatch(workspace_id):
            raise SnapshotError("Workspace ID is invalid.")
        with self._lock:
            path = self.workspace_root / workspace_id
            try:
                info = path.lstat()
            except FileNotFoundError:
                return
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                raise SnapshotError("Workspace cleanup target is not a private directory.")
            shutil.rmtree(path)
