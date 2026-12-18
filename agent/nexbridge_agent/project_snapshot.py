from __future__ import annotations

import hashlib
import os
import secrets
import stat
import struct
from dataclasses import dataclass
from pathlib import Path


_SNAPSHOT_DOMAIN = b"NEXBRIDGE-PROJECT-SNAPSHOT\x00v1\x00"
_DIRECTORY = b"D"
_REGULAR_FILE = b"F"
_CHUNK_SIZE = 1024 * 1024
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY_FLAG = getattr(os, "O_DIRECTORY", 0)
_PATH_FLAG = getattr(os, "O_PATH", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


@dataclass(frozen=True, slots=True)
class SnapshotLimits:
    max_total_bytes: int = 256 * 1024 * 1024
    max_file_bytes: int = 64 * 1024 * 1024
    max_entries: int = 20_000
    max_depth: int = 64
    max_path_bytes: int = 4096

    def __post_init__(self) -> None:
        for name in (
            "max_total_bytes",
            "max_file_bytes",
            "max_entries",
            "max_depth",
            "max_path_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer.")
        if self.max_file_bytes > self.max_total_bytes:
            raise ValueError("Per-file snapshot limit cannot exceed total snapshot limit.")


@dataclass(frozen=True, slots=True)
class SnapshotResult:
    path: Path | None
    sha256: str
    entry_count: int
    total_bytes: int
    format_version: int = 1


@dataclass(slots=True)
class _WalkState:
    digest: object
    limits: SnapshotLimits
    entry_count: int = 0
    total_bytes: int = 0


def _metadata_signature(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _open_directory_chain(path: Path) -> int:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_PATH"):
        raise RuntimeError("Secure project snapshots require O_NOFOLLOW, O_DIRECTORY, and O_PATH support.")
    candidate = Path(path)
    if not candidate.is_absolute() or ".." in candidate.parts or candidate == Path("/"):
        raise ValueError("Snapshot paths must be absolute non-root paths with no traversal components.")
    descriptor = os.open("/", os.O_RDONLY | _DIRECTORY_FLAG | _CLOEXEC)
    try:
        for component in candidate.parts[1:]:
            if component in {"", ".", ".."}:
                raise ValueError("Snapshot path contains an invalid component.")
            child = os.open(
                component,
                os.O_RDONLY | _DIRECTORY_FLAG | _NOFOLLOW | _CLOEXEC,
                dir_fd=descriptor,
            )
            os.close(descriptor)
            descriptor = child
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode):
            raise PermissionError("Snapshot path must resolve to a real directory.")
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _record_header(state: _WalkState, kind: bytes, relative: bytes, mode: int, size: int) -> None:
    if len(relative) > state.limits.max_path_bytes:
        raise ValueError("Project snapshot path exceeds the configured limit.")
    state.digest.update(struct.pack(">I", len(relative)))
    state.digest.update(relative)
    state.digest.update(kind)
    state.digest.update(struct.pack(">IQ", mode & 0o777, size))


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("Short write while creating project snapshot.")
        view = view[written:]


def _walk_directory(
    source_fd: int,
    destination_fd: int | None,
    *,
    relative: bytes,
    depth: int,
    state: _WalkState,
    expected_owner_uid: int | None,
    require_single_link: bool,
) -> None:
    if depth > state.limits.max_depth:
        raise ValueError("Project snapshot exceeds the maximum directory depth.")

    before_info = os.fstat(source_fd)
    if not stat.S_ISDIR(before_info.st_mode):
        raise PermissionError("Project tree contains a non-directory traversal target.")
    if expected_owner_uid is not None and before_info.st_uid != expected_owner_uid:
        raise PermissionError("Snapshot directory ownership does not match the Executor UID.")
    before_names = sorted(os.listdir(source_fd), key=os.fsencode)
    directory_mode = stat.S_IMODE(before_info.st_mode) & 0o777
    _record_header(state, _DIRECTORY, relative, directory_mode, 0)

    for name in before_names:
        name_bytes = os.fsencode(name)
        if name in {"", ".", ".."} or b"/" in name_bytes or b"\x00" in name_bytes:
            raise ValueError("Project tree contains an invalid path component.")
        child_relative = name_bytes if not relative else relative + b"/" + name_bytes
        if len(child_relative) > state.limits.max_path_bytes:
            raise ValueError("Project snapshot path exceeds the configured limit.")

        state.entry_count += 1
        if state.entry_count > state.limits.max_entries:
            raise ValueError("Project snapshot exceeds the configured entry-count limit.")

        before = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
        if expected_owner_uid is not None and before.st_uid != expected_owner_uid:
            raise PermissionError("Snapshot entry ownership does not match the Executor UID.")
        if stat.S_ISLNK(before.st_mode):
            raise PermissionError("Project snapshot refuses symbolic links; replace them with regular files or directories.")
        child_mode = stat.S_IMODE(before.st_mode) & 0o777

        if stat.S_ISDIR(before.st_mode):
            child_source_fd = os.open(
                name,
                os.O_RDONLY | _DIRECTORY_FLAG | _NOFOLLOW | _CLOEXEC,
                dir_fd=source_fd,
            )
            child_destination_fd: int | None = None
            try:
                opened = os.fstat(child_source_fd)
                if _metadata_signature(opened) != _metadata_signature(before):
                    raise PermissionError("Project directory changed while the snapshot was opening it.")
                if destination_fd is not None:
                    os.mkdir(name, mode=0o700, dir_fd=destination_fd)
                    child_destination_fd = os.open(
                        name,
                        os.O_RDONLY | _DIRECTORY_FLAG | _NOFOLLOW | _CLOEXEC,
                        dir_fd=destination_fd,
                    )
                _walk_directory(
                    child_source_fd,
                    child_destination_fd,
                    relative=child_relative,
                    depth=depth + 1,
                    state=state,
                    expected_owner_uid=expected_owner_uid,
                    require_single_link=require_single_link,
                )
                after = os.fstat(child_source_fd)
                if _metadata_signature(after) != _metadata_signature(opened):
                    raise PermissionError("Project directory changed while its snapshot was being created.")
                if destination_fd is not None:
                    os.fchmod(child_destination_fd, child_mode)
                    os.fsync(child_destination_fd)
            finally:
                if child_destination_fd is not None:
                    os.close(child_destination_fd)
                os.close(child_source_fd)
            continue

        if not stat.S_ISREG(before.st_mode):
            raise PermissionError("Project snapshot refuses sockets, FIFOs, devices, and other special files.")
        if require_single_link and before.st_nlink != 1:
            raise PermissionError("Published snapshot files must not have hardlink aliases.")
        if before.st_size < 0 or before.st_size > state.limits.max_file_bytes:
            raise ValueError("Project file exceeds the configured per-file snapshot limit.")
        if state.total_bytes + before.st_size > state.limits.max_total_bytes:
            raise ValueError("Project snapshot exceeds the configured total-byte limit.")

        path_file_fd = os.open(
            name,
            _PATH_FLAG | _NOFOLLOW | _CLOEXEC,
            dir_fd=source_fd,
        )
        source_file_fd: int | None = None
        destination_file_fd: int | None = None
        try:
            path_info = os.fstat(path_file_fd)
            if (
                not stat.S_ISREG(path_info.st_mode)
                or _metadata_signature(path_info) != _metadata_signature(before)
                or (expected_owner_uid is not None and path_info.st_uid != expected_owner_uid)
                or (require_single_link and path_info.st_nlink != 1)
            ):
                raise PermissionError("Project file changed, has unsafe ownership, or became a special file while the snapshot was opening it.")
            source_file_fd = os.open(
                f"/proc/self/fd/{path_file_fd}",
                os.O_RDONLY | _CLOEXEC | _NONBLOCK,
            )
            opened = os.fstat(source_file_fd)
            if not stat.S_ISREG(opened.st_mode) or _metadata_signature(opened) != _metadata_signature(path_info):
                raise PermissionError("Pinned project file identity changed before it could be read.")
            if destination_fd is not None:
                destination_file_fd = os.open(
                    name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC,
                    0o600,
                    dir_fd=destination_fd,
                )
            _record_header(state, _REGULAR_FILE, child_relative, child_mode, before.st_size)
            read_bytes = 0
            while True:
                chunk = os.read(source_file_fd, _CHUNK_SIZE)
                if not chunk:
                    break
                read_bytes += len(chunk)
                if read_bytes > state.limits.max_file_bytes or state.total_bytes + len(chunk) > state.limits.max_total_bytes:
                    raise ValueError("Project file or tree grew beyond the configured snapshot limit.")
                state.digest.update(chunk)
                if destination_file_fd is not None:
                    _write_all(destination_file_fd, chunk)
            after = os.fstat(source_file_fd)
            if (
                read_bytes != before.st_size
                or _metadata_signature(after) != _metadata_signature(opened)
            ):
                raise PermissionError("Project file changed while its snapshot bytes were being read.")
            if destination_file_fd is not None:
                os.fchmod(destination_file_fd, child_mode)
                os.fsync(destination_file_fd)
            state.total_bytes += read_bytes
        finally:
            if destination_file_fd is not None:
                os.close(destination_file_fd)
            if source_file_fd is not None:
                os.close(source_file_fd)
            os.close(path_file_fd)

    after_info = os.fstat(source_fd)
    after_names = sorted(os.listdir(source_fd), key=os.fsencode)
    if (
        _metadata_signature(after_info) != _metadata_signature(before_info)
        or after_names != before_names
    ):
        raise PermissionError("Project directory entries changed during snapshot traversal.")


def _walk_project(
    source_fd: int,
    destination_fd: int | None,
    limits: SnapshotLimits,
    *,
    expected_owner_uid: int | None = None,
    require_single_link: bool = False,
) -> SnapshotResult:
    digest = hashlib.sha256()
    digest.update(_SNAPSHOT_DOMAIN)
    state = _WalkState(digest=digest, limits=limits)
    root_info = os.fstat(source_fd)
    _walk_directory(
        source_fd,
        destination_fd,
        relative=b"",
        depth=0,
        state=state,
        expected_owner_uid=expected_owner_uid,
        require_single_link=require_single_link,
    )
    if destination_fd is not None:
        os.fchmod(destination_fd, stat.S_IMODE(root_info.st_mode) & 0o777)
        os.fsync(destination_fd)
    return SnapshotResult(
        path=None,
        sha256=digest.hexdigest(),
        entry_count=state.entry_count,
        total_bytes=state.total_bytes,
    )


def compute_project_digest(
    project_root: Path,
    *,
    limits: SnapshotLimits = SnapshotLimits(),
    expected_owner_uid: int | None = None,
    require_single_link: bool = False,
) -> SnapshotResult:
    source_fd = _open_directory_chain(Path(project_root))
    try:
        return _walk_project(
            source_fd,
            None,
            limits,
            expected_owner_uid=expected_owner_uid,
            require_single_link=require_single_link,
        )
    finally:
        os.close(source_fd)


def _remove_tree_at(parent_fd: int, name: str) -> None:
    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=parent_fd)
        return
    descriptor = os.open(
        name,
        os.O_RDONLY | _DIRECTORY_FLAG | _NOFOLLOW | _CLOEXEC,
        dir_fd=parent_fd,
    )
    try:
        os.fchmod(descriptor, 0o700)
        for child in os.listdir(descriptor):
            _remove_tree_at(descriptor, child)
    finally:
        os.close(descriptor)
    os.rmdir(name, dir_fd=parent_fd)


def copy_project_snapshot(
    project_root: Path,
    snapshot_store: Path,
    *,
    expected_sha256: str | None = None,
    limits: SnapshotLimits = SnapshotLimits(),
) -> SnapshotResult:
    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or any(character not in "0123456789abcdef" for character in expected_sha256)
    ):
        raise ValueError("Expected snapshot digest must be a lowercase SHA-256 hex string.")

    store_fd = _open_directory_chain(Path(snapshot_store))
    try:
        source_fd = _open_directory_chain(Path(project_root))
    except Exception:
        os.close(store_fd)
        raise
    temporary_name = f".snapshot-{secrets.token_hex(16)}"
    try:
        store_info = os.fstat(store_fd)
        if (
            store_info.st_uid != os.geteuid()
            or stat.S_IMODE(store_info.st_mode) != 0o700
        ):
            raise PermissionError("Snapshot store must be owned by the Executor UID with mode 0700.")

        os.mkdir(temporary_name, mode=0o700, dir_fd=store_fd)
        temporary_fd = os.open(
            temporary_name,
            os.O_RDONLY | _DIRECTORY_FLAG | _NOFOLLOW | _CLOEXEC,
            dir_fd=store_fd,
        )
        try:
            result = _walk_project(source_fd, temporary_fd, limits)
            if expected_sha256 is not None and result.sha256 != expected_sha256:
                raise PermissionError("Copied project snapshot does not match the owner-approved digest.")
        finally:
            os.close(temporary_fd)

        destination_name = result.sha256
        try:
            existing = os.stat(destination_name, dir_fd=store_fd, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if not stat.S_ISDIR(existing.st_mode) or existing.st_uid != os.geteuid():
                raise PermissionError("Existing content-addressed snapshot has unsafe ownership or type.")
            existing_path = Path(snapshot_store) / destination_name
            verified = compute_project_digest(
                existing_path,
                limits=limits,
                expected_owner_uid=os.geteuid(),
                require_single_link=True,
            )
            if verified.sha256 != result.sha256:
                raise PermissionError("Existing content-addressed snapshot failed digest verification.")
            _remove_tree_at(store_fd, temporary_name)
            return SnapshotResult(
                path=existing_path,
                sha256=result.sha256,
                entry_count=result.entry_count,
                total_bytes=result.total_bytes,
            )

        os.rename(
            temporary_name,
            destination_name,
            src_dir_fd=store_fd,
            dst_dir_fd=store_fd,
        )
        os.fsync(store_fd)
        return SnapshotResult(
            path=Path(snapshot_store) / destination_name,
            sha256=result.sha256,
            entry_count=result.entry_count,
            total_bytes=result.total_bytes,
        )
    except Exception:
        try:
            _remove_tree_at(store_fd, temporary_name)
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(store_fd)
        os.close(source_fd)
