from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .service_runtime import reject_extended_acl


_PROJECT_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_SNAPSHOT_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
_DEFAULT_MAX_FILES = 20_000
_DEFAULT_MAX_FILE_BYTES = 64 * 1024 * 1024
_DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_DEFAULT_MAX_DEPTH = 32
_DEFAULT_MAX_PATH_BYTES = 4096
_CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class Workspace:
    workspace_id: str
    project_id: str
    snapshot_id: str
    digest: str
    source_generation: str
    executor_uid: int


@dataclass(frozen=True)
class Snapshot:
    project_id: str
    snapshot_id: str
    digest: str
    source_generation: str
    file_count: int
    total_bytes: int


@dataclass(frozen=True)
class _Entry:
    path: str
    kind: str
    mode: int
    size: int
    digest: str
    source_identity: tuple[int, ...]


class ProjectStoreError(RuntimeError):
    """A fail-closed Project Store validation or storage error."""


class ProjectStore:
    """Trusted Project Store snapshots, workspaces, publication and recovery.

    The service owns source access and private storage. Broker and Executor
    clients receive opaque identities; the Executor receives only an
    authenticated, ownership-checked workspace directory descriptor.
    Publication is generation-checked and journaled before atomic exchange.
    """

    def __init__(
        self,
        *,
        source_root: Path,
        store_root: Path,
        max_files: int = _DEFAULT_MAX_FILES,
        max_file_bytes: int = _DEFAULT_MAX_FILE_BYTES,
        max_total_bytes: int = _DEFAULT_MAX_TOTAL_BYTES,
        max_depth: int = _DEFAULT_MAX_DEPTH,
        max_path_bytes: int = _DEFAULT_MAX_PATH_BYTES,
        workspace_gid: int | None = None,
        project_write_gid: int | None = None,
    ) -> None:
        self.source_root = self._existing_directory(source_root, "source root")
        selected_workspace_gid = os.getegid() if workspace_gid is None else workspace_gid
        if type(selected_workspace_gid) is not int or selected_workspace_gid <= 0:
            raise ValueError("Workspace group must be a non-root numeric GID.")
        if selected_workspace_gid not in {os.getegid(), *os.getgroups()}:
            raise PermissionError("Project Store must belong to the dedicated workspace group.")
        self.workspace_gid = selected_workspace_gid
        selected_project_write_gid = os.getegid() if project_write_gid is None else project_write_gid
        if type(selected_project_write_gid) is not int or selected_project_write_gid <= 0:
            raise ValueError("Project-write group must be a non-root numeric GID.")
        if selected_project_write_gid not in (set(os.getgroups()) | {os.getegid()}):
            raise PermissionError("Project Store must belong to the dedicated project-write group.")
        self.project_write_gid = selected_project_write_gid
        self.store_root = self._existing_directory(store_root, "store root")
        if self.source_root == self.store_root:
            raise ValueError("Source and Project Store roots must be separate.")
        if self.store_root.is_relative_to(self.source_root) or self.source_root.is_relative_to(self.store_root):
            raise ValueError("Source and Project Store roots must not contain one another.")
        reject_extended_acl(self.store_root, "Project Store root")
        store_info = self.store_root.lstat()
        if store_info.st_uid != os.geteuid() or stat.S_IMODE(store_info.st_mode) != 0o700:
            raise PermissionError("Project Store root must be private and service-owned.")
        limits = (max_files, max_file_bytes, max_total_bytes, max_depth, max_path_bytes)
        if any(type(value) is not int or value <= 0 for value in limits):
            raise ValueError("Project Store limits must be positive integers.")
        if max_file_bytes > max_total_bytes:
            raise ValueError("Per-file limit cannot exceed the total snapshot limit.")
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_depth = max_depth
        self.max_path_bytes = max_path_bytes
        self.snapshots_root = self.store_root / "snapshots"
        self.workspaces_root = self.store_root / "workspaces"
        self.staging_root = self.store_root / "staging"
        self.workspace_records_root = self.store_root / "workspace-records"
        self.transactions_root = self.store_root / "publication-transactions"
        self._workspace_lock = threading.RLock()
        self._publication_lock = threading.RLock()
        for directory in (self.snapshots_root, self.workspaces_root, self.staging_root, self.workspace_records_root, self.transactions_root):
            directory.mkdir(mode=0o700, exist_ok=True)
            reject_extended_acl(directory, f"Project Store {directory.name} directory")
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or directory.is_symlink():
                raise ProjectStoreError("Project Store internal paths must be real directories.")
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PermissionError("Project Store internal directories must be private and service-owned.")
        self.recover_publications()
        self._recover_orphaned_workspaces()

    def _recover_orphaned_workspaces(self) -> None:
        """Reconcile workspace materialization with its durable ownership record.

        A workspace is renamed into its final directory before its ownership
        record is committed. A process or host crash in that interval leaves
        an unreachable directory. No Executor can have received its FD because
        create_bound_workspace has not returned yet, so removing that directory
        is safe. Conversely, malformed records or pending publication markers
        are ambiguous and stop startup rather than trigger destructive cleanup.
        """
        workspaces_changed = False
        records_changed = False
        staging_changed = False

        with self._workspace_lock:
            for entry in list(os.scandir(self.workspaces_root)):
                workspace_id = entry.name
                if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
                    raise ProjectStoreError("Workspace store contains an invalid entry name.")
                info = entry.stat(follow_symlinks=False)
                if (
                    not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_gid != self.workspace_gid
                    or stat.S_IMODE(info.st_mode) != 0o770
                ):
                    raise ProjectStoreError("Workspace store contains an untrusted directory.")

                record_path = self.workspace_records_root / f"{workspace_id}.json"
                pending_path = self.workspace_records_root / f"{workspace_id}.pending-transaction"
                try:
                    record = self._read_trusted_workspace_record(record_path)
                except ProjectStoreError as exc:
                    if isinstance(exc.__cause__, FileNotFoundError):
                        # A missing ownership record is not proof that the workspace
                        # was never handed to the Executor. Preserve the directory
                        # and stop startup.
                        raise ProjectStoreError(
                            "Workspace ownership record is missing; recovery retained the workspace."
                        ) from exc
                    raise ProjectStoreError(
                        "Workspace ownership record is corrupt or untrusted during recovery."
                    ) from exc
                expected_fields = {
                    "version", "workspace_id", "project_id", "snapshot_id",
                    "digest", "source_generation", "executor_uid", "state",
                }
                if (
                    not isinstance(record, dict)
                    or set(record) != expected_fields
                    or type(record.get("version")) is not int
                    or record.get("version") != 1
                    or record.get("workspace_id") != workspace_id
                    or record.get("state") not in {"created", "opened"}
                    or type(record.get("executor_uid")) is not int
                    or record["executor_uid"] <= 0
                    or not isinstance(record.get("digest"), str)
                    or not re.fullmatch(r"[a-f0-9]{64}", record["digest"])
                    or not isinstance(record.get("source_generation"), str)
                    or not re.fullmatch(r"[a-f0-9]{64}", record["source_generation"])
                ):
                    raise ProjectStoreError("Workspace ownership record fields are invalid during recovery.")
                self._validate_project_id(record["project_id"])
                self._validate_snapshot_id(record["snapshot_id"])

            for entry in list(os.scandir(self.workspace_records_root)):
                if entry.name.endswith(".pending-transaction"):
                    workspace_id = entry.name[:-len(".pending-transaction")]
                    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
                        raise ProjectStoreError("Workspace pending-transaction marker name is invalid.")
                    try:
                        transaction_id = self._read_trusted_pending_transaction(
                            self.workspace_records_root / entry.name
                        )
                        journal = self._read_publication_journal(transaction_id)
                    except (OSError, UnicodeDecodeError, ValueError, ProjectStoreError) as exc:
                        raise ProjectStoreError("Workspace pending-transaction marker is invalid.") from exc
                    if journal is None or journal.get("workspace_id") != workspace_id:
                        raise ProjectStoreError("Pending publication marker has no matching durable journal.")
                    try:
                        self._read_trusted_workspace_record(
                            self.workspace_records_root / f"{workspace_id}.json"
                        )
                    except ProjectStoreError as exc:
                        raise ProjectStoreError(
                            "Pending publication marker has no ownership record."
                        ) from exc
                    continue
                if entry.name.endswith(".json"):
                    workspace_id = entry.name[:-5]
                    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
                        raise ProjectStoreError("Workspace ownership record name is invalid.")
                    workspace_path = self.workspaces_root / workspace_id
                    if workspace_path.exists() or workspace_path.is_symlink():
                        continue
                    record_path = self.workspace_records_root / entry.name
                    try:
                        stale_record = self._read_trusted_workspace_record(record_path)
                    except ProjectStoreError as exc:
                        raise ProjectStoreError(
                            "Stale workspace record is corrupt or untrusted."
                        ) from exc
                    expected_fields = {
                        "version", "workspace_id", "project_id", "snapshot_id",
                        "digest", "source_generation", "executor_uid", "state",
                    }
                    if (
                        not isinstance(stale_record, dict)
                        or set(stale_record) != expected_fields
                        or type(stale_record.get("version")) is not int
                        or stale_record.get("version") != 1
                        or stale_record.get("workspace_id") != workspace_id
                        or stale_record.get("state") not in {"created", "opened"}
                        or type(stale_record.get("executor_uid")) is not int
                        or stale_record["executor_uid"] <= 0
                        or not isinstance(stale_record.get("digest"), str)
                        or not re.fullmatch(r"[a-f0-9]{64}", stale_record["digest"])
                        or not isinstance(stale_record.get("source_generation"), str)
                        or not re.fullmatch(r"[a-f0-9]{64}", stale_record["source_generation"])
                    ):
                        raise ProjectStoreError("Stale workspace record fields are invalid.")
                    self._validate_project_id(stale_record["project_id"])
                    self._validate_snapshot_id(stale_record["snapshot_id"])
                    pending_path = self.workspace_records_root / f"{workspace_id}.pending-transaction"
                    if pending_path.exists() or pending_path.is_symlink():
                        raise ProjectStoreError("Missing workspace still has a pending publication marker.")
                    # The directory may have been unlinked or moved while
                    # an Executor still holds an open descriptor. A stale record
                    # is ambiguous and must not be silently discarded.
                    raise ProjectStoreError(
                        "Workspace directory is missing while its ownership record remains; recovery stopped."
                    )
                if entry.name.startswith(".") and entry.name.endswith(".tmp"):
                    if not re.fullmatch(r"\.[A-Za-z0-9_-]{16,64}\.[0-9a-f]{16}\.tmp", entry.name):
                        raise ProjectStoreError("Workspace record temporary file name is invalid.")
                    temporary_info = entry.stat(follow_symlinks=False)
                    if (
                        not stat.S_ISREG(temporary_info.st_mode)
                        or temporary_info.st_uid != os.geteuid()
                        or temporary_info.st_nlink != 1
                        or stat.S_IMODE(temporary_info.st_mode) not in {0o400, 0o600}
                    ):
                        raise ProjectStoreError("Workspace record temporary file is not trusted.")
                    (self.workspace_records_root / entry.name).unlink()
                    records_changed = True
                    continue
                raise ProjectStoreError("Workspace records directory contains an unknown entry.")

            for entry in list(os.scandir(self.staging_root)):
                if not re.fullmatch(r"(?:snapshot|workspace)-[A-Za-z0-9_-]{16,64}", entry.name):
                    raise ProjectStoreError("Project Store staging directory contains an unknown entry.")
                info = entry.stat(follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                    raise ProjectStoreError("Project Store staging entry is not a service-owned directory.")
                self._remove_staging(self.staging_root / entry.name)
                staging_changed = True

            for changed, directory in (
                (workspaces_changed, self.workspaces_root),
                (records_changed, self.workspace_records_root),
                (staging_changed, self.staging_root),
            ):
                if changed:
                    descriptor = os.open(
                        directory,
                        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                    )
                    try:
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)

    @staticmethod
    def _existing_directory(path: Path, label: str) -> Path:
        value = Path(path)
        if not value.is_absolute() or value.is_symlink():
            raise ValueError(f"Project Store {label} must be an absolute non-symlink path.")
        resolved = value.resolve(strict=True)
        info = resolved.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Project Store {label} must be a directory.")
        return resolved

    @staticmethod
    def _validate_project_id(project_id: str) -> str:
        if (
            not isinstance(project_id, str)
            or not project_id
            or len(project_id) > 64
            or project_id in {".", ".."}
            or any(character not in _PROJECT_ID_CHARS for character in project_id)
        ):
            raise ValueError("Project ID is invalid.")
        return project_id

    @staticmethod
    def _validate_snapshot_id(snapshot_id: str) -> str:
        if (
            not isinstance(snapshot_id, str)
            or not snapshot_id
            or len(snapshot_id) > 64
            or any(character not in _SNAPSHOT_ID_CHARS for character in snapshot_id)
        ):
            raise ValueError("Snapshot ID is invalid.")
        return snapshot_id

    def _open_source(self, project_id: str) -> tuple[int, int]:
        path = self.source_root / self._validate_project_id(project_id)
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ProjectStoreError("Granted source project could not be opened safely.") from exc
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode):
            os.close(descriptor)
            raise ProjectStoreError("Granted source project is not a directory.")
        return descriptor, info.st_dev

    def _read_trusted_snapshot_metadata(self, path: Path) -> dict[str, object]:
        """Read immutable snapshot metadata through one no-follow file descriptor."""
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        max_bytes = 64 * 1024
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ProjectStoreError("Approved snapshot metadata is unavailable or unsafe.") from exc

        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.geteuid()
                or stat.S_IMODE(before.st_mode) != 0o400
                or before.st_size > max_bytes
            ):
                raise ProjectStoreError("Snapshot metadata is not a trusted immutable regular file.")

            payload = bytearray()
            while len(payload) <= max_bytes:
                chunk = os.read(
                    descriptor,
                    min(_CHUNK_SIZE, max_bytes + 1 - len(payload)),
                )
                if not chunk:
                    break
                payload.extend(chunk)

            after = os.fstat(descriptor)
            if (
                len(payload) > max_bytes
                or before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or len(payload) != after.st_size
            ):
                raise ProjectStoreError("Snapshot metadata changed or exceeded its size limit while being read.")

            try:
                metadata = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProjectStoreError("Snapshot metadata is not valid UTF-8 JSON.") from exc

            if not isinstance(metadata, dict):
                raise ProjectStoreError("Snapshot metadata must contain a JSON object.")
            return metadata
        except OSError as exc:
            raise ProjectStoreError("Approved snapshot metadata could not be read safely.") from exc
        finally:
            os.close(descriptor)

    def _read_trusted_workspace_record(self, path: Path) -> dict[str, object]:
        """Read a workspace ownership record from one pinned no-follow descriptor."""
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ProjectStoreError("Workspace ownership record is unavailable or unsafe.") from exc

        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o400
                or before.st_size > 4096
            ):
                raise ProjectStoreError("Workspace ownership record is not trusted.")

            payload = bytearray()
            while len(payload) <= 4096:
                chunk = os.read(descriptor, min(_CHUNK_SIZE, 4097 - len(payload)))
                if not chunk:
                    break
                payload.extend(chunk)

            after = os.fstat(descriptor)
            if (
                len(payload) > 4096
                or before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or len(payload) != after.st_size
            ):
                raise ProjectStoreError("Workspace ownership record changed or exceeded its size limit.")

            try:
                record = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProjectStoreError("Workspace ownership record is corrupt.") from exc

            if not isinstance(record, dict):
                raise ProjectStoreError("Workspace ownership record must be a JSON object.")
            return record
        except OSError as exc:
            raise ProjectStoreError("Workspace ownership record could not be read safely.") from exc
        finally:
            os.close(descriptor)

    def _read_trusted_pending_transaction(self, path: Path) -> str:
        """Read a pending transaction marker from one pinned no-follow descriptor."""
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ProjectStoreError("Pending publication marker is unavailable or unsafe.") from exc

        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_size > 64
            ):
                raise ProjectStoreError("Pending publication marker is not trusted.")

            payload = bytearray()
            while len(payload) <= 64:
                chunk = os.read(descriptor, min(_CHUNK_SIZE, 65 - len(payload)))
                if not chunk:
                    break
                payload.extend(chunk)

            after = os.fstat(descriptor)
            if (
                len(payload) > 64
                or before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or len(payload) != after.st_size
            ):
                raise ProjectStoreError("Pending publication marker changed or exceeded its size limit.")

            try:
                transaction_id = payload.decode("ascii")
            except UnicodeDecodeError as exc:
                raise ProjectStoreError("Pending publication marker is not ASCII.") from exc

            return self._validate_snapshot_id(transaction_id)
        except OSError as exc:
            raise ProjectStoreError("Pending publication marker could not be read safely.") from exc
        finally:
            os.close(descriptor)

    def _pending_publication_exists(self, workspace_id: str) -> bool:
        """Check a marker without following links; validate any existing entry."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
            raise ProjectStoreError("Workspace ID is invalid.")

        name = f"{workspace_id}.pending-transaction"
        directory_fd = os.open(
            self.workspace_records_root,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            try:
                os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
        finally:
            os.close(directory_fd)

        # O_NOFOLLOW rejects a symlink; the reader pins and validates the file.
        self._read_trusted_pending_transaction(self.workspace_records_root / name)
        return True

    def _read_file(self, parent_fd: int, name: str, device: int) -> tuple[bytes, os.stat_result]:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(name, flags, dir_fd=parent_fd)
        except OSError as exc:
            raise ProjectStoreError("Project file could not be opened without following links.") from exc
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_dev != device
                or before.st_nlink != 1
                or before.st_size > self.max_file_bytes
            ):
                raise ProjectStoreError("Snapshot contains an unsupported, linked, cross-device, or oversized file.")
            chunks = bytearray()
            while True:
                chunk = os.read(descriptor, min(_CHUNK_SIZE, self.max_file_bytes + 1 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
                if len(chunks) > self.max_file_bytes:
                    raise ProjectStoreError("Snapshot file exceeded its size limit while being read.")
            after = os.fstat(descriptor)
            if (
                before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or len(chunks) != after.st_size
            ):
                raise ProjectStoreError("Project file changed while snapshotting.")
            return bytes(chunks), after
        finally:
            os.close(descriptor)

    @staticmethod
    def _mount_id_for_fd(descriptor: int) -> int:
        libc = ctypes.CDLL(None, use_errno=True)
        statx = getattr(libc, "statx", None)
        if statx is None:
            raise ProjectStoreError("Kernel statx mount identity is required for Project Store traversal.")
        buffer = ctypes.create_string_buffer(256)
        result = statx(descriptor, b"", 0x1000, 0x1000, ctypes.byref(buffer))
        if result != 0:
            error = ctypes.get_errno()
            raise ProjectStoreError("Could not inspect Project Store mount identity: " + os.strerror(error))
        return int(ctypes.c_uint64.from_buffer(buffer, 144).value)

    @staticmethod
    def _mount_id_at(parent_fd: int, name: str) -> int:
        libc = ctypes.CDLL(None, use_errno=True)
        statx = getattr(libc, "statx", None)
        if statx is None:
            raise ProjectStoreError("Kernel statx mount identity is required for Project Store traversal.")
        buffer = ctypes.create_string_buffer(256)
        result = statx(parent_fd, os.fsencode(name), 0x100, 0x1000, ctypes.byref(buffer))
        if result != 0:
            error = ctypes.get_errno()
            raise ProjectStoreError("Could not inspect Project Store entry mount identity: " + os.strerror(error))
        return int(ctypes.c_uint64.from_buffer(buffer, 144).value)

    def _scan(self, root_fd: int, device: int) -> tuple[list[_Entry], int]:
        root_mount_id = self._mount_id_for_fd(root_fd)
        entries: list[_Entry] = []
        total = 0

        def walk(directory_fd: int, prefix: str, depth: int) -> None:
            nonlocal total
            if depth > self.max_depth:
                raise ProjectStoreError("Snapshot directory depth limit exceeded.")
            try:
                names = os.listdir(directory_fd)
            except OSError as exc:
                raise ProjectStoreError("Project directory could not be enumerated.") from exc
            normalized: list[tuple[bytes, str]] = []
            seen: set[str] = set()
            for name in names:
                if (
                    not isinstance(name, str)
                    or name in {"", ".", ".."}
                    or "/" in name
                    or "\x00" in name
                    or unicodedata.normalize("NFC", name) != name
                ):
                    raise ProjectStoreError("Project contains an ambiguous or unsupported path name.")
                try:
                    encoded = name.encode("utf-8", errors="strict")
                except UnicodeEncodeError as exc:
                    raise ProjectStoreError("Project path is not valid UTF-8.") from exc
                if name in seen:
                    raise ProjectStoreError("Project contains duplicate normalized paths.")
                seen.add(name)
                normalized.append((encoded, name))
            for encoded, name in sorted(normalized):
                relative = f"{prefix}/{name}" if prefix else name
                if len(relative.encode("utf-8")) > self.max_path_bytes:
                    raise ProjectStoreError("Snapshot path length limit exceeded.")
                metadata = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if self._mount_id_at(directory_fd, name) != root_mount_id:
                    raise ProjectStoreError("Snapshot rejects bind mounts and mount crossings.")
                if metadata.st_dev != device:
                    raise ProjectStoreError("Snapshot rejects cross-device entries.")
                if stat.S_ISDIR(metadata.st_mode):
                    child_fd = os.open(
                        name,
                        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                        dir_fd=directory_fd,
                    )
                    try:
                        opened = os.fstat(child_fd)
                        if opened.st_dev != metadata.st_dev or opened.st_ino != metadata.st_ino:
                            raise ProjectStoreError("Project directory changed during traversal.")
                        entries.append(_Entry(
                            relative,
                            "directory",
                            metadata.st_mode & 0o111,
                            0,
                            "",
                            (
                                metadata.st_dev,
                                metadata.st_ino,
                                metadata.st_mode,
                                metadata.st_uid,
                                metadata.st_gid,
                                metadata.st_size,
                                metadata.st_mtime_ns,
                                metadata.st_ctime_ns,
                            ),
                        ))
                        if len(entries) > self.max_files:
                            raise ProjectStoreError("Snapshot entry-count limit exceeded.")
                        walk(child_fd, relative, depth + 1)
                    finally:
                        os.close(child_fd)
                elif stat.S_ISREG(metadata.st_mode):
                    content, opened = self._read_file(directory_fd, name, device)
                    total += len(content)
                    if total > self.max_total_bytes:
                        raise ProjectStoreError("Snapshot total-size limit exceeded.")
                    entries.append(_Entry(
                        relative,
                        "file",
                        opened.st_mode & 0o111,
                        len(content),
                        hashlib.sha256(content).hexdigest(),
                        (
                            opened.st_dev,
                            opened.st_ino,
                            opened.st_mode,
                            opened.st_uid,
                            opened.st_gid,
                            opened.st_size,
                            opened.st_mtime_ns,
                            opened.st_ctime_ns,
                        ),
                    ))
                    if len(entries) > self.max_files:
                        raise ProjectStoreError("Snapshot entry-count limit exceeded.")
                else:
                    raise ProjectStoreError("Snapshot rejects symlinks and special filesystem entries.")

        walk(root_fd, "", 0)
        entries.sort(key=lambda item: item.path.encode("utf-8"))
        return entries, total

    @staticmethod
    def _source_generation(root_info: os.stat_result, entries: list[_Entry]) -> str:
        def identity(info: os.stat_result) -> list[int]:
            return [
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_uid,
                info.st_gid,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            ]

        payload = {
            "version": 1,
            "policy": "nexbridge-source-generation-v1",
            "root": identity(root_info),
            "entries": [
                {"path": entry.path, "identity": list(entry.source_identity)}
                for entry in entries
            ],
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _manifest(entries: list[_Entry]) -> bytes:
        payload = {
            "version": 1,
            "policy": "nexbridge-project-snapshot-v1",
            "entries": [
                {
                    "path": entry.path,
                    "type": entry.kind,
                    "executable": bool(entry.mode),
                    "size": entry.size,
                    "sha256": entry.digest,
                }
                for entry in entries
            ],
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def _remove_staging(self, path: Path) -> None:
        """Remove one Project Store-owned tree without crossing trust boundaries.

        The target must be a direct child of a configured staging/workspace
        root or the source root. Traversal is descriptor-relative and rejects
        symlinks, hard links, special files, mount crossings and ownership
        changes. Any uncertainty aborts without deleting the remaining tree.
        """
        candidate = Path(path)
        allowed_parents = {
            self.staging_root,
            self.workspaces_root,
            self.source_root,
        }
        parent = candidate.parent
        if parent not in allowed_parents or candidate.name in {"", ".", ".."}:
            raise ProjectStoreError("Refusing to remove a path outside a configured Project Store root.")

        parent_fd = os.open(
            parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            try:
                root_info = os.stat(candidate.name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                return
            if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.geteuid():
                raise ProjectStoreError("Refusing to remove an untrusted staging root.")
            parent_mount_id = self._mount_id_for_fd(parent_fd)
            if self._mount_id_at(parent_fd, candidate.name) != parent_mount_id:
                raise ProjectStoreError("Refusing to remove a staging root on another mount.")
            root_fd = os.open(
                candidate.name,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=parent_fd,
            )
            try:
                opened_root = os.fstat(root_fd)
                if (opened_root.st_dev, opened_root.st_ino) != (root_info.st_dev, root_info.st_ino):
                    raise ProjectStoreError("Staging root changed during safe removal.")
                parent_info = os.fstat(parent_fd)
                self._remove_tree_contents(
                    root_fd,
                    opened_root.st_dev,
                    parent_mount_id,
                    (parent_info.st_dev, parent_info.st_ino),
                )
                os.fchmod(root_fd, 0o700)
            finally:
                os.close(root_fd)
            current = os.stat(candidate.name, dir_fd=parent_fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (root_info.st_dev, root_info.st_ino):
                raise ProjectStoreError("Staging root identity changed before removal.")
            os.rmdir(candidate.name, dir_fd=parent_fd)
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)

    def _remove_tree_contents(
        self,
        directory_fd: int,
        device: int,
        mount_id: int,
        expected_parent: tuple[int, int],
    ) -> None:
        parent_fd = os.open(
            "..",
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=directory_fd,
        )
        try:
            actual_parent = os.fstat(parent_fd)
            if (actual_parent.st_dev, actual_parent.st_ino) != expected_parent:
                raise ProjectStoreError(
                    "Staging directory was moved outside its expected parent during safe removal."
                )
        finally:
            os.close(parent_fd)

        for name in os.listdir(directory_fd):
            metadata = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if metadata.st_dev != device or self._mount_id_at(directory_fd, name) != mount_id:
                raise ProjectStoreError("Refusing to remove an entry across a filesystem or mount boundary.")
            if stat.S_ISDIR(metadata.st_mode):
                child_fd = os.open(
                    name,
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory_fd,
                )
                try:
                    opened = os.fstat(child_fd)
                    if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
                        raise ProjectStoreError("Staging directory changed during safe removal.")

                    expected_parent_info = os.fstat(directory_fd)
                    self._remove_tree_contents(
                        child_fd,
                        device,
                        mount_id,
                        (expected_parent_info.st_dev, expected_parent_info.st_ino),
                    )
                    os.fchmod(child_fd, 0o700)
                finally:
                    os.close(child_fd)
                current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if (current.st_dev, current.st_ino) != (metadata.st_dev, metadata.st_ino):
                    raise ProjectStoreError("Staging directory identity changed before removal.")
                os.rmdir(name, dir_fd=directory_fd)
            elif stat.S_ISREG(metadata.st_mode):
                if metadata.st_nlink != 1:
                    raise ProjectStoreError("Refusing to remove a hard-linked staging file.")
                os.unlink(name, dir_fd=directory_fd)
            else:
                raise ProjectStoreError("Refusing to remove a symlink or special staging entry.")
        os.fsync(directory_fd)

    def _copy_tree(self, source_fd: int, destination_fd: int, device: int, *, destination_gid: int | None = None) -> None:
        for name in sorted(os.listdir(source_fd), key=lambda item: item.encode("utf-8")):
            metadata = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
            if metadata.st_dev != device or self._mount_id_at(source_fd, name) != self._mount_id_for_fd(source_fd):
                raise ProjectStoreError("Snapshot rejects mount crossings.")
            if stat.S_ISDIR(metadata.st_mode):
                os.mkdir(name, 0o770, dir_fd=destination_fd)
                src_child = os.open(name, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0), dir_fd=source_fd)
                dst_child = os.open(name, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0), dir_fd=destination_fd)
                try:
                    if destination_gid is not None:
                        os.fchown(dst_child, -1, destination_gid)
                    self._copy_tree(src_child, dst_child, device, destination_gid=destination_gid)
                    os.fsync(dst_child)
                    os.fchmod(dst_child, 0o770 if destination_gid is not None else 0o555)
                finally:
                    os.close(src_child)
                    os.close(dst_child)
            elif stat.S_ISREG(metadata.st_mode):
                content, opened = self._read_file(source_fd, name, device)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                target = os.open(name, flags, 0o600, dir_fd=destination_fd)
                try:
                    view = memoryview(content)
                    while view:
                        written = os.write(target, view)
                        view = view[written:]
                    os.fsync(target)
                    if destination_gid is not None:
                        os.fchown(target, -1, destination_gid)
                        os.fchmod(target, 0o770 if opened.st_mode & 0o111 else 0o660)
                    else:
                        os.fchmod(target, 0o555 if opened.st_mode & 0o111 else 0o444)
                finally:
                    os.close(target)
            else:
                raise ProjectStoreError("Snapshot rejects symlinks and special filesystem entries.")
        os.fsync(destination_fd)

    def create_snapshot(self, project_id: str) -> Snapshot:
        project_id = self._validate_project_id(project_id)
        source_fd, device = self._open_source(project_id)
        snapshot_id = secrets.token_urlsafe(18).replace("-", "_")
        staging = self.staging_root / f"snapshot-{snapshot_id}"
        final = self.snapshots_root / snapshot_id
        staging_created = False
        try:
            staging.mkdir(mode=0o700)
            staging_created = True
            before_entries, before_bytes = self._scan(source_fd, device)
            before_manifest = self._manifest(before_entries)
            before_generation = self._source_generation(os.fstat(source_fd), before_entries)
            tree = staging / "tree"
            tree.mkdir(mode=0o700)
            destination_fd = os.open(tree, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            try:
                self._copy_tree(source_fd, destination_fd, device)
            finally:
                os.close(destination_fd)
            after_entries, after_bytes = self._scan(source_fd, device)
            copied_fd = os.open(tree, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            try:
                copied_entries, copied_bytes = self._scan(copied_fd, os.fstat(copied_fd).st_dev)
            finally:
                os.close(copied_fd)
            after_manifest = self._manifest(after_entries)
            copied_manifest = self._manifest(copied_entries)
            after_generation = self._source_generation(os.fstat(source_fd), after_entries)
            if (
                before_manifest != after_manifest
                or before_manifest != copied_manifest
                or before_generation != after_generation
                or before_bytes != after_bytes
                or before_bytes != copied_bytes
            ):
                raise ProjectStoreError("Source changed during snapshot capture; snapshot rejected.")
            digest = hashlib.sha256(before_manifest).hexdigest()
            metadata = {
                "version": 1,
                "project_id": project_id,
                "snapshot_id": snapshot_id,
                "digest": digest,
                "source_generation": before_generation,
                "file_count": sum(entry.kind == "file" for entry in before_entries),
                "entry_count": len(before_entries),
                "total_bytes": before_bytes,
                "manifest": json.loads(before_manifest.decode("utf-8")),
            }
            metadata_path = staging / "manifest.json"
            descriptor = os.open(metadata_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                encoded = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
                view = memoryview(encoded)
                while view:
                    written = os.write(descriptor, view)
                    view = view[written:]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.chmod(metadata_path, 0o400)
            os.chmod(tree, 0o555)
            directory_fd = os.open(staging, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            os.rename(staging, final)
            parent_fd = os.open(self.snapshots_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
            return Snapshot(
                project_id=project_id,
                snapshot_id=snapshot_id,
                digest=digest,
                source_generation=before_generation,
                file_count=metadata["file_count"],
                total_bytes=before_bytes,
            )
        except Exception:
            if staging_created and staging.exists():
                self._remove_staging(staging)
            raise
        finally:
            os.close(source_fd)

    def inspect_package_script(
        self,
        *,
        project_id: str,
        snapshot_id: str,
        digest: str,
        source_generation: str,
        script_name: str,
    ) -> tuple[str, str]:
        """Return one bounded script body from a verified immutable snapshot."""
        project_id = self._validate_project_id(project_id)
        snapshot_id = self._validate_snapshot_id(snapshot_id)
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or not isinstance(source_generation, str)
            or len(source_generation) != 64
        ):
            raise ValueError("Snapshot binding is invalid.")
        try:
            int(digest, 16)
            int(source_generation, 16)
        except ValueError as exc:
            raise ValueError("Snapshot binding is malformed.") from exc
        if (
            not isinstance(script_name, str)
            or not re.fullmatch(r"[A-Za-z0-9:_-]{1,80}", script_name)
        ):
            raise ValueError("Package script name is invalid.")

        snapshot = self.snapshots_root / snapshot_id
        if snapshot.is_symlink() or not snapshot.is_dir():
            raise ProjectStoreError("Approved snapshot does not exist.")
        metadata_path = snapshot / "manifest.json"
        metadata = self._read_trusted_snapshot_metadata(metadata_path)
        if (
            metadata.get("version") != 1
            or metadata.get("project_id") != project_id
            or metadata.get("snapshot_id") != snapshot_id
            or metadata.get("digest") != digest
            or metadata.get("source_generation") != source_generation
        ):
            raise ProjectStoreError("Snapshot approval binding does not match stored metadata.")

        tree = snapshot / "tree"
        tree_fd = os.open(
            tree,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            device = os.fstat(tree_fd).st_dev
            entries, total = self._scan(tree_fd, device)
            manifest_bytes = self._manifest(entries)
            actual_digest = hashlib.sha256(manifest_bytes).hexdigest()
            actual_file_count = sum(entry.kind == "file" for entry in entries)
            if (
                actual_digest != digest
                or metadata.get("entry_count") != len(entries)
                or metadata.get("file_count") != actual_file_count
                or metadata.get("total_bytes") != total
            ):
                raise ProjectStoreError("Snapshot tree does not match its immutable manifest.")
            package_entries = [entry for entry in entries if entry.path == "package.json"]
            if len(package_entries) != 1 or package_entries[0].kind != "file":
                raise ProjectStoreError("Snapshot package.json is missing or is not a regular file.")
            package_bytes, _ = self._read_file(tree_fd, "package.json", device)
            package_entry = package_entries[0]
            if hashlib.sha256(package_bytes).hexdigest() != package_entry.digest:
                raise ProjectStoreError("Snapshot package.json does not match its manifest.")
            try:
                package = json.loads(package_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProjectStoreError("Snapshot package.json is not valid UTF-8 JSON.") from exc
            scripts = package.get("scripts") if isinstance(package, dict) else None
            script_body = scripts.get(script_name) if isinstance(scripts, dict) else None
            if not isinstance(script_body, str) or len(script_body) > 8_000:
                raise ProjectStoreError("Requested package script is missing or exceeds the display limit.")
            return script_body, hashlib.sha256(package_bytes).hexdigest()
        finally:
            os.close(tree_fd)

    def create_workspace(self, snapshot_id: str) -> Path:
        snapshot_id = self._validate_snapshot_id(snapshot_id)
        snapshot = self.snapshots_root / snapshot_id
        if snapshot.is_symlink() or not snapshot.is_dir():
            raise ProjectStoreError("Approved snapshot does not exist.")
        metadata_path = snapshot / "manifest.json"
        metadata = self._read_trusted_snapshot_metadata(metadata_path)
        if (
            metadata.get("snapshot_id") != snapshot_id
            or metadata.get("version") != 1
            or not isinstance(metadata.get("project_id"), str)
            or not isinstance(metadata.get("digest"), str)
            or len(metadata["digest"]) != 64
            or not isinstance(metadata.get("source_generation"), str)
            or len(metadata["source_generation"]) != 64
        ):
            raise ProjectStoreError("Snapshot metadata identity is invalid.")
        try:
            int(metadata["digest"], 16)
            int(metadata["source_generation"], 16)
        except ValueError as exc:
            raise ProjectStoreError("Snapshot metadata digest or source generation is malformed.") from exc
        tree = snapshot / "tree"
        tree_fd = os.open(tree, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            entries, total = self._scan(tree_fd, os.fstat(tree_fd).st_dev)
        finally:
            os.close(tree_fd)
        manifest = self._manifest(entries)
        digest = hashlib.sha256(manifest).hexdigest()
        if digest != metadata.get("digest") or total != metadata.get("total_bytes"):
            raise ProjectStoreError("Snapshot content no longer matches its approved digest.")
        workspace_id = secrets.token_urlsafe(18).replace("-", "_")
        staging = self.staging_root / f"workspace-{workspace_id}"
        workspace = self.workspaces_root / workspace_id
        staging_created = False
        try:
            staging.mkdir(mode=0o770)
            staging_created = True
            staging_fd = os.open(staging, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fchown(staging_fd, -1, self.workspace_gid)
                os.fchmod(staging_fd, 0o770)
            finally:
                os.close(staging_fd)
            source_fd = os.open(tree, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            destination_fd = os.open(staging, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            try:
                self._copy_workspace(source_fd, destination_fd, os.fstat(source_fd).st_dev)
            finally:
                os.close(source_fd)
                os.close(destination_fd)
            os.rename(staging, workspace)
            parent_fd = os.open(self.workspaces_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
            return workspace
        except Exception:
            if staging_created and staging.exists():
                self._remove_staging(staging)
            raise

    def create_bound_workspace(
        self,
        *,
        project_id: str,
        snapshot_id: str,
        digest: str,
        source_generation: str,
        executor_uid: int,
    ) -> Workspace:
        """Materialize a workspace and durably persist its trusted ownership binding.

        The returned object contains no filesystem path. The Executor can open
        the workspace only through the authenticated FD-handoff endpoint after
        this ownership record has been committed. Startup recovery removes a
        workspace left behind if the process crashes before the record commit.
        """
        project_id = self._validate_project_id(project_id)
        snapshot_id = self._validate_snapshot_id(snapshot_id)
        if (
            type(executor_uid) is not int
            or executor_uid <= 0
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not isinstance(source_generation, str)
            or not re.fullmatch(r"[a-f0-9]{64}", source_generation)
        ):
            raise ValueError("Workspace approval binding is invalid.")

        snapshot_root = self.snapshots_root / snapshot_id
        metadata_path = snapshot_root / "manifest.json"
        metadata = self._read_trusted_snapshot_metadata(metadata_path)
        if (
            metadata.get("version") != 1
            or metadata.get("project_id") != project_id
            or metadata.get("snapshot_id") != snapshot_id
            or metadata.get("digest") != digest
            or metadata.get("source_generation") != source_generation
        ):
            raise ProjectStoreError("Workspace request does not match the approved snapshot.")

        workspace_path = self.create_workspace(snapshot_id)
        workspace_id = workspace_path.name
        record = Workspace(
            workspace_id=workspace_id,
            project_id=project_id,
            snapshot_id=snapshot_id,
            digest=digest,
            source_generation=source_generation,
            executor_uid=executor_uid,
        )
        record_path = self.workspace_records_root / f"{workspace_id}.json"
        temporary_path = self.workspace_records_root / f".{workspace_id}.{secrets.token_hex(8)}.tmp"
        payload = {
            "version": 1,
            "workspace_id": record.workspace_id,
            "project_id": record.project_id,
            "snapshot_id": record.snapshot_id,
            "digest": record.digest,
            "source_generation": record.source_generation,
            "executor_uid": record.executor_uid,
            "state": "created",
        }
        try:
            descriptor = os.open(
                temporary_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
                view = memoryview(encoded)
                while view:
                    written = os.write(descriptor, view)
                    view = view[written:]
                os.fsync(descriptor)
                os.fchmod(descriptor, 0o400)
            finally:
                os.close(descriptor)
            os.rename(temporary_path, record_path)
            records_fd = os.open(
                self.workspace_records_root,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            )
            try:
                os.fsync(records_fd)
            finally:
                os.close(records_fd)
        except Exception:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            self._remove_staging(workspace_path)
            raise
        return record

    def open_bound_workspace_fd(
        self,
        *,
        workspace_id: str,
        project_id: str,
        snapshot_id: str,
        digest: str,
        source_generation: str,
        executor_uid: int,
    ) -> int:
        """Serialize FD handoff against workspace abort and release.

        Lock order: publication operations may acquire _publication_lock
        before this method acquires _workspace_lock. Workspace lifecycle
        operations must not acquire _publication_lock while holding
        _workspace_lock.
        """
        with self._workspace_lock:
            return self._open_bound_workspace_fd_unlocked(
                workspace_id=workspace_id,
                project_id=project_id,
                snapshot_id=snapshot_id,
                digest=digest,
                source_generation=source_generation,
                executor_uid=executor_uid,
            )

    def _open_bound_workspace_fd_unlocked(
        self,
        *,
        workspace_id: str,
        project_id: str,
        snapshot_id: str,
        digest: str,
        source_generation: str,
        executor_uid: int,
    ) -> int:
        """Open a validated workspace directory for Broker-only FD handoff."""
        workspace_id = self._validate_snapshot_id(workspace_id)
        project_id = self._validate_project_id(project_id)
        snapshot_id = self._validate_snapshot_id(snapshot_id)
        if (
            type(executor_uid) is not int
            or executor_uid <= 0
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not isinstance(source_generation, str)
            or not re.fullmatch(r"[a-f0-9]{64}", source_generation)
        ):
            raise ValueError("Workspace open binding is invalid.")

        record_path = self.workspace_records_root / f"{workspace_id}.json"
        record_fd = os.open(
            record_path,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        try:
            record_info = os.fstat(record_fd)
            if (
                not stat.S_ISREG(record_info.st_mode)
                or record_info.st_uid != os.geteuid()
                or record_info.st_nlink != 1
                or stat.S_IMODE(record_info.st_mode) != 0o400
                or record_info.st_size > 4096
            ):
                raise ProjectStoreError("Workspace ownership record is not trusted.")
            chunks = bytearray()
            while len(chunks) <= 4096:
                chunk = os.read(record_fd, 4097 - len(chunks))
                if not chunk:
                    break
                chunks.extend(chunk)
            if len(chunks) > 4096:
                raise ProjectStoreError("Workspace ownership record exceeds its size limit.")
            record = json.loads(chunks.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProjectStoreError("Workspace ownership record is unavailable or malformed.") from exc
        finally:
            os.close(record_fd)

        expected = {
            "version": 1,
            "workspace_id": workspace_id,
            "project_id": project_id,
            "snapshot_id": snapshot_id,
            "digest": digest,
            "source_generation": source_generation,
            "executor_uid": executor_uid,
            "state": record.get("state"),
        }
        if record.get("state") not in {"created", "opened"} or record != expected:
            raise PermissionError("Workspace FD request does not match its persisted ownership record.")
        parent_fd = os.open(
            self.workspaces_root,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        try:
            before = os.stat(workspace_id, dir_fd=parent_fd, follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode):
                raise ProjectStoreError("Workspace is not a real directory.")
            workspace_fd = os.open(
                workspace_id,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                dir_fd=parent_fd,
            )
        finally:
            os.close(parent_fd)
        info = os.fstat(workspace_fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)
            or info.st_uid != os.geteuid()
            or info.st_gid != self.workspace_gid
            or stat.S_IMODE(info.st_mode) != 0o770
        ):
            os.close(workspace_fd)
            raise ProjectStoreError("Workspace directory ownership or group access is not trusted.")
        try:
            if record["state"] == "created":
                updated = dict(record)
                updated["state"] = "opened"
                temporary = self.workspace_records_root / f".{workspace_id}.{secrets.token_hex(8)}.tmp"
                record_write_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                try:
                    encoded = json.dumps(updated, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    view = memoryview(encoded)
                    while view:
                        written = os.write(record_write_fd, view)
                        view = view[written:]
                    os.fsync(record_write_fd)
                    os.fchmod(record_write_fd, 0o400)
                finally:
                    os.close(record_write_fd)
                os.replace(temporary, record_path)
                records_fd = os.open(self.workspace_records_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
                try:
                    os.fsync(records_fd)
                finally:
                    os.close(records_fd)
    
        except Exception:
            os.close(workspace_fd)
            raise
        return workspace_fd

    def _release_bound_workspace_unlocked(self, *, workspace_id: str, executor_uid: int) -> bool:
        """Release only a workspace assigned to the authenticated Executor UID."""
        workspace_id = self._validate_snapshot_id(workspace_id)
        if type(executor_uid) is not int or executor_uid <= 0:
            raise ValueError("Workspace Executor identity is invalid.")
        record_path = self.workspace_records_root / f"{workspace_id}.json"
        try:
            record = self._read_trusted_workspace_record(record_path)
        except ProjectStoreError as exc:
            if isinstance(exc.__cause__, FileNotFoundError):
                return False
            raise
        if (
            record.get("version") != 1
            or record.get("workspace_id") != workspace_id
            or record.get("state") not in {"created", "opened"}
            or type(record.get("executor_uid")) is not int
        ):
            raise ProjectStoreError("Workspace ownership record is invalid.")
        if record["executor_uid"] != executor_uid:
            raise PermissionError("Workspace is not assigned to this Executor identity.")
        if record["state"] == "opened":
            # Project Store has no trusted attestation from the root-owned
            # systemd scope controller. An Executor UID or caller assertion
            # alone cannot prove that descendants released every workspace FD.
            return False

        workspace_path = self.workspaces_root / workspace_id
        if self._pending_publication_exists(workspace_id):
            return False
        if workspace_path.is_symlink():
            raise ProjectStoreError("Workspace path is not a real directory.")
        if workspace_path.exists():
            if not workspace_path.is_dir():
                raise ProjectStoreError("Workspace path is not a directory.")
            workspace_info = workspace_path.stat()
            proc_root = Path("/proc")
            if proc_root.is_dir():
                for process_entry in proc_root.iterdir():
                    if not process_entry.name.isdecimal() or int(process_entry.name) == os.getpid():
                        continue
                    try:
                        cwd_info = os.stat(process_entry / "cwd")
                    except (FileNotFoundError, PermissionError, ProcessLookupError, OSError):
                        continue
                    if (cwd_info.st_dev, cwd_info.st_ino) == (workspace_info.st_dev, workspace_info.st_ino):
                        return False
            self._remove_staging(workspace_path)
        record_path.unlink()
        records_fd = os.open(
            self.workspace_records_root,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(records_fd)
        finally:
            os.close(records_fd)
        return True

    def _copy_workspace(self, source_fd: int, destination_fd: int, device: int) -> None:
        for name in sorted(os.listdir(source_fd), key=lambda item: item.encode("utf-8")):
            metadata = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
            if metadata.st_dev != device:
                raise ProjectStoreError("Snapshot workspace rejects mount crossings.")
            if stat.S_ISDIR(metadata.st_mode):
                os.mkdir(name, 0o770, dir_fd=destination_fd)
                src_child = os.open(name, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0), dir_fd=source_fd)
                dst_child = os.open(name, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0), dir_fd=destination_fd)
                try:
                    os.fchown(dst_child, -1, self.workspace_gid)
                    self._copy_workspace(src_child, dst_child, device)
                    os.fchmod(dst_child, 0o770)
                finally:
                    os.close(src_child)
                    os.close(dst_child)
            elif stat.S_ISREG(metadata.st_mode):
                content, opened = self._read_file(source_fd, name, device)
                target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=destination_fd)
                try:
                    os.fchown(target, -1, self.workspace_gid)
                    view = memoryview(content)
                    while view:
                        written = os.write(target, view)
                        view = view[written:]
                    os.fsync(target)
                    os.fchmod(target, 0o770 if opened.st_mode & 0o111 else 0o660)
                finally:
                    os.close(target)
            else:
                raise ProjectStoreError("Workspace materialization encountered an unsupported entry.")
        os.fsync(destination_fd)

    def release_bound_workspace(self, *, workspace_id: str, executor_uid: int) -> bool:
        """Serialize cleanup and refuse removal while a child or transaction owns the workspace."""
        with self._workspace_lock:
            return self._release_bound_workspace_unlocked(
                workspace_id=workspace_id,
                executor_uid=executor_uid,
            )

    def abort_bound_workspace(self, *, workspace_id: str, allowed_projects: set[str]) -> bool:
        """Broker may abort only a workspace that Executor has never opened."""
        workspace_id = self._validate_snapshot_id(workspace_id)
        with self._workspace_lock:
            record_path = self.workspace_records_root / f"{workspace_id}.json"
            try:
                record = self._read_trusted_workspace_record(record_path)
            except ProjectStoreError as exc:
                if isinstance(exc.__cause__, FileNotFoundError):
                    return False
                raise ProjectStoreError(
                    "Workspace ownership record is unavailable or untrusted."
                ) from exc
            if record.get("workspace_id") != workspace_id or record.get("state") != "created" or record.get("project_id") not in allowed_projects:
                raise PermissionError("Broker may abort only its allowlisted workspace before Executor opens it.")
            executor_uid = record.get("executor_uid")
            if type(executor_uid) is not int or executor_uid <= 0:
                raise ProjectStoreError("Workspace Executor identity is invalid.")
            return self._release_bound_workspace_unlocked(
                workspace_id=workspace_id,
                executor_uid=executor_uid,
            )

    def _validate_publication_journal_record(
        self, transaction_id: str, record: dict[str, object]
    ) -> dict[str, object]:
        """Validate every persisted identity and path component before recovery."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", transaction_id):
            raise ProjectStoreError("Publication journal filename identity is invalid.")
        if not isinstance(record, dict):
            raise ProjectStoreError("Publication journal must contain an object.")
        required = {
            "transaction_id", "workspace_id", "project_id", "snapshot_id",
            "digest", "source_generation", "process_id", "executor_uid",
            "execution_status", "state",
        }
        optional = {
            "workspace_digest", "reason", "stage_name", "original_inode",
            "created_at_ns", "stage_inode", "source_inode", "retained_name",
            "recovery", "workspace_cleanup_pending",
        }
        if not required.issubset(record) or set(record) - required - optional:
            raise ProjectStoreError("Publication journal fields are invalid.")
        if record.get("transaction_id") != transaction_id:
            raise ProjectStoreError("Publication journal transaction identity is invalid.")
        workspace_id = record.get("workspace_id")
        if not isinstance(workspace_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
            raise ProjectStoreError("Publication journal workspace identity is invalid.")
        try:
            self._validate_project_id(record.get("project_id"))
            self._validate_snapshot_id(record.get("snapshot_id"))
        except (TypeError, ValueError) as exc:
            raise ProjectStoreError("Publication journal project or snapshot identity is invalid.") from exc
        for key in ("digest", "source_generation"):
            value = record.get(key)
            if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
                raise ProjectStoreError(f"Publication journal {key} is invalid.")
        if "workspace_digest" in record and (
            not isinstance(record["workspace_digest"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", record["workspace_digest"])
        ):
            raise ProjectStoreError("Publication journal workspace digest is invalid.")
        process_id = record.get("process_id")
        if not isinstance(process_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", process_id):
            raise ProjectStoreError("Publication journal process identity is invalid.")
        if type(record.get("executor_uid")) is not int or record["executor_uid"] <= 0:
            raise ProjectStoreError("Publication journal Executor identity is invalid.")
        execution_status = record.get("execution_status")
        if not isinstance(execution_status, str) or execution_status not in {"completed", "failed", "stopped"}:
            raise ProjectStoreError("Publication journal execution status is invalid.")
        state = record.get("state")
        if not isinstance(state, str) or state not in {"conflict", "copying", "prepared", "swapped", "committed", "failed", "needs_review"}:
            raise ProjectStoreError("Publication journal state is invalid.")
        if "reason" in record and (not isinstance(record["reason"], str) or len(record["reason"]) > 256):
            raise ProjectStoreError("Publication journal reason is invalid.")
        if "recovery" in record and (not isinstance(record["recovery"], str) or len(record["recovery"]) > 128):
            raise ProjectStoreError("Publication journal recovery metadata is invalid.")
        if "workspace_cleanup_pending" in record and type(record["workspace_cleanup_pending"]) is not bool:
            raise ProjectStoreError("Publication journal cleanup marker is invalid.")

        has_stage = "stage_name" in record
        if state in {"copying", "prepared", "swapped", "committed"} and not has_stage:
            raise ProjectStoreError("Publication journal staging identity is missing.")
        if state in {"copying", "prepared", "swapped", "committed"} and (
            "original_inode" not in record or "created_at_ns" not in record
        ):
            raise ProjectStoreError("Publication journal original generation identity is incomplete.")
        if has_stage:
            expected_stage = f".nexbridge-stage-{transaction_id}"
            if record["stage_name"] != expected_stage:
                raise ProjectStoreError("Publication journal staging path is invalid.")
        if state in {"prepared", "swapped", "committed"}:
            if "stage_inode" not in record or "source_inode" not in record:
                raise ProjectStoreError("Publication journal exchanged generation identity is incomplete.")
            if record.get("retained_name") != f"old-{transaction_id}":
                raise ProjectStoreError("Publication journal retained path is invalid.")
            for key in ("original_inode", "stage_inode", "source_inode"):
                value = record.get(key)
                if (
                    not isinstance(value, list)
                    or len(value) != 2
                    or any(type(part) is not int or part < 0 for part in value)
                ):
                    raise ProjectStoreError(f"Publication journal {key} is invalid.")
        elif "retained_name" in record and record["retained_name"] != f"old-{transaction_id}":
            raise ProjectStoreError("Publication journal retained path is invalid.")
        if "original_inode" in record:
            value = record["original_inode"]
            if not isinstance(value, list) or len(value) != 2 or any(type(part) is not int or part < 0 for part in value):
                raise ProjectStoreError("Publication journal original inode is invalid.")
        if "created_at_ns" in record and (type(record["created_at_ns"]) is not int or record["created_at_ns"] <= 0):
            raise ProjectStoreError("Publication journal creation timestamp is invalid.")
        return record

    def _write_publication_journal(self, transaction_id: str, record: dict[str, object]) -> None:
        self._validate_publication_journal_record(transaction_id, record)
        final = self.transactions_root / f"{transaction_id}.json"
        temporary = self.transactions_root / f".{transaction_id}.{secrets.token_hex(8)}.tmp"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            payload = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                view = view[written:]
            os.fsync(descriptor)
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
        os.replace(temporary, final)
        directory_fd = os.open(
            self.transactions_root,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    def _read_publication_journal(self, transaction_id: str) -> dict[str, object] | None:
        if not isinstance(transaction_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", transaction_id):
            raise ProjectStoreError("Publication journal lookup identity is invalid.")

        path = self.transactions_root / f"{transaction_id}.json"
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            descriptor = os.open(path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ProjectStoreError("Publication journal is unavailable or not a trusted regular file.") from exc

        max_bytes = 64 * 1024
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size > max_bytes
            ):
                raise ProjectStoreError("Publication journal ownership, size, or permissions are not trusted.")

            payload = bytearray()
            while len(payload) <= max_bytes:
                chunk = os.read(
                    descriptor,
                    min(8192, max_bytes + 1 - len(payload)),
                )
                if not chunk:
                    break
                payload.extend(chunk)

            if len(payload) > max_bytes:
                raise ProjectStoreError("Publication journal exceeds the maximum allowed size.")

            try:
                record = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProjectStoreError("Publication journal is corrupt or unavailable.") from exc
        except OSError as exc:
            raise ProjectStoreError("Publication journal is corrupt or unavailable.") from exc
        finally:
            os.close(descriptor)

        return self._validate_publication_journal_record(transaction_id, record)

    def _exchange_project_directories(self, source_root_fd: int, project_id: str, stage_name: str) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            raise ProjectStoreError("Atomic directory exchange requires Linux renameat2 support.")
        renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        renameat2.restype = ctypes.c_int
        result = renameat2(
            source_root_fd,
            os.fsencode(project_id),
            source_root_fd,
            os.fsencode(stage_name),
            2,
        )
        if result != 0:
            error = ctypes.get_errno()
            raise ProjectStoreError("Atomic Project Store publication exchange failed: " + os.strerror(error))

    def _ensure_retained_root(self, source_root_fd: int) -> int:
        name = ".nexbridge-retained"
        try:
            os.mkdir(name, 0o2770, dir_fd=source_root_fd)
        except FileExistsError:
            pass
        descriptor = os.open(
            name,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=source_root_fd,
        )
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode) or info.st_gid != self.project_write_gid:
            os.close(descriptor)
            raise PermissionError("Retained generation directory has an unexpected group or type.")
        os.fchown(descriptor, -1, self.project_write_gid)
        os.fchmod(descriptor, 0o2770)
        return descriptor

    def _remove_pending_publication(
        self, workspace_id: str, transaction_id: str
    ) -> None:
        if not isinstance(workspace_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{16,64}", workspace_id
        ):
            raise ProjectStoreError("Pending publication workspace identity is invalid.")
        if not isinstance(transaction_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{16,64}", transaction_id
        ):
            raise ProjectStoreError("Pending publication transaction identity is invalid.")

        marker = self.workspace_records_root / f"{workspace_id}.pending-transaction"
        try:
            actual_transaction_id = self._read_trusted_pending_transaction(marker)
        except ProjectStoreError as exc:
            if isinstance(exc.__cause__, FileNotFoundError):
                return
            raise

        if actual_transaction_id != transaction_id:
            raise ProjectStoreError(
                "Pending publication marker belongs to a different transaction."
            )

        marker.unlink()
        directory_fd = os.open(
            self.workspace_records_root,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    def recover_publications(self) -> list[dict[str, object]]:
        recovered: list[dict[str, object]] = []
        with self._publication_lock:
            # Validate the complete journal set before opening paths for recovery
            # mutations. A later corrupt journal must not be discovered only
            # after an earlier transaction has already been moved or deleted.
            journals: list[tuple[str, dict[str, object]]] = []
            for journal_path in sorted(self.transactions_root.iterdir(), key=lambda item: item.name):
                if not journal_path.name.endswith(".json"):
                    raise ProjectStoreError("Publication transaction directory contains an unknown entry.")
                transaction_id = journal_path.name[:-5]
                record = self._read_publication_journal(transaction_id)
                if record is not None:
                    journals.append((transaction_id, record))

            source_root_fd = os.open(
                self.source_root,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            )
            try:
                for transaction_id, record in journals:
                    state = record.get("state")
                    if state == "committed":
                        # Publication is durable. A crash may have happened
                        # after the committed journal was fsynced but before
                        # the pending-workspace marker was removed.
                        workspace_id = record.get("workspace_id")
                        if not isinstance(workspace_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
                            raise ProjectStoreError("Committed publication workspace identity is invalid.")
                        self._remove_pending_publication(workspace_id, transaction_id)
                        continue
                    if state in {"conflict", "failed", "needs_review"}:
                        continue
                    project_id = self._validate_project_id(str(record.get("project_id", "")))
                    stage_name = str(record.get("stage_name", ""))
                    if not re.fullmatch(r"\.nexbridge-stage-[A-Za-z0-9_-]{16,128}", stage_name):
                        raise ProjectStoreError("Publication journal staging identity is invalid.")
                    stage_path = self.source_root / stage_name
                    retained_name = str(record.get("retained_name", ""))
                    retained_path = self.source_root / ".nexbridge-retained" / retained_name if retained_name else None
                    if state == "copying":
                        if stage_path.exists() or stage_path.is_symlink():
                            self._remove_staging(stage_path)
                        # Publication recovery cannot prove that the Executor's
                        # systemd scope is empty. Retain its workspace and the
                        # pending marker; never call release_bound_workspace here.
                        record["state"] = "failed"
                        record["recovery"] = "discarded-incomplete-stage"
                        record["workspace_cleanup_pending"] = True
                        self._write_publication_journal(transaction_id, record)
                        recovered.append(record)
                        continue
                    if state not in {"prepared", "swapped"}:
                        record["state"] = "needs_review"
                        record["recovery"] = "unknown-transaction-state"
                        self._write_publication_journal(transaction_id, record)
                        recovered.append(record)
                        continue
                    try:
                        current = os.stat(project_id, dir_fd=source_root_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        current = None
                    stage_info = None
                    if stage_path.exists() and not stage_path.is_symlink():
                        stage_info = stage_path.lstat()
                    source_inode = record.get("source_inode")
                    stage_inode = record.get("stage_inode")
                    exchanged = (
                        current is not None
                        and stage_info is not None
                        and [current.st_dev, current.st_ino] == source_inode
                        and [stage_info.st_dev, stage_info.st_ino] == record.get("original_inode")
                    )
                    not_exchanged = (
                        current is not None
                        and stage_info is not None
                        and [current.st_dev, current.st_ino] == record.get("original_inode")
                        and [stage_info.st_dev, stage_info.st_ino] == stage_inode
                    )
                    if state == "prepared" and not_exchanged:
                        self._remove_staging(stage_path)
                        record["state"] = "failed"
                        record["recovery"] = "exchange-not-performed"
                        self._write_publication_journal(transaction_id, record)
                        self._remove_pending_publication(str(record["workspace_id"]), transaction_id)
                        recovered.append(record)
                        continue
                    if state == "prepared" and not exchanged:
                        record["state"] = "needs_review"
                        record["recovery"] = "directory-identities-ambiguous"
                        self._write_publication_journal(transaction_id, record)
                        recovered.append(record)
                        continue
                    if exchanged:
                        record["state"] = "swapped"
                        self._write_publication_journal(transaction_id, record)
                    if record.get("state") == "swapped":
                        expected_published_inode = record.get("source_inode")
                        try:
                            published_info = os.stat(
                                project_id,
                                dir_fd=source_root_fd,
                                follow_symlinks=False,
                            )
                        except FileNotFoundError as exc:
                            raise ProjectStoreError(
                                "Swapped publication has no active project generation."
                            ) from exc
                        if (
                            not stat.S_ISDIR(published_info.st_mode)
                            or published_info.st_uid != os.geteuid()
                            or published_info.st_gid != self.project_write_gid
                            or stat.S_IMODE(published_info.st_mode) != 0o770
                            or expected_published_inode
                            != [published_info.st_dev, published_info.st_ino]
                        ):
                            raise ProjectStoreError(
                                "Swapped publication active project generation identity is not trusted."
                            )

                        retained_fd = self._ensure_retained_root(source_root_fd)
                        try:
                            try:
                                stage_info = os.stat(
                                    stage_name,
                                    dir_fd=source_root_fd,
                                    follow_symlinks=False,
                                )
                            except FileNotFoundError:
                                stage_info = None

                            if stage_info is not None:
                                original_inode = record.get("original_inode")
                                if (
                                    not stat.S_ISDIR(stage_info.st_mode)
                                    or stage_info.st_uid != os.geteuid()
                                    or original_inode != [
                                        stage_info.st_dev,
                                        stage_info.st_ino,
                                    ]
                                ):
                                    raise ProjectStoreError(
                                        "Staging generation type, owner, or inode identity is not trusted."
                                    )

                                if not retained_name:
                                    retained_name = f"old-{transaction_id}"
                                    record["retained_name"] = retained_name

                                try:
                                    os.stat(
                                        retained_name,
                                        dir_fd=retained_fd,
                                        follow_symlinks=False,
                                    )
                                except FileNotFoundError:
                                    pass
                                else:
                                    raise ProjectStoreError(
                                        "Retained generation destination already exists."
                                    )

                                os.rename(
                                    stage_name,
                                    retained_name,
                                    src_dir_fd=source_root_fd,
                                    dst_dir_fd=retained_fd,
                                )

                            else:
                                if not retained_name:
                                    raise ProjectStoreError(
                                        "Retained generation identity is missing."
                                    )

                                try:
                                    retained_info = os.stat(
                                        retained_name,
                                        dir_fd=retained_fd,
                                        follow_symlinks=False,
                                    )
                                except FileNotFoundError as exc:
                                    record["state"] = "needs_review"
                                    record["recovery"] = "previous-generation-missing"
                                    self._write_publication_journal(transaction_id, record)
                                    recovered.append(record)
                                    continue

                                original_inode = record.get("original_inode")
                                if (
                                    not stat.S_ISDIR(retained_info.st_mode)
                                    or retained_info.st_uid != os.geteuid()
                                    or original_inode != [
                                        retained_info.st_dev,
                                        retained_info.st_ino,
                                    ]
                                ):
                                    raise ProjectStoreError(
                                        "Retained generation type, owner, or inode identity is not trusted."
                                    )

                            os.fsync(retained_fd)
                        finally:
                            os.close(retained_fd)
                        os.fsync(source_root_fd)
                        try:
                            confirmed_published_info = os.stat(
                                project_id,
                                dir_fd=source_root_fd,
                                follow_symlinks=False,
                            )
                        except FileNotFoundError as exc:
                            raise ProjectStoreError(
                                "Published project generation disappeared before recovery commit."
                            ) from exc
                        if (
                            not stat.S_ISDIR(confirmed_published_info.st_mode)
                            or confirmed_published_info.st_uid != os.geteuid()
                            or confirmed_published_info.st_gid != self.project_write_gid
                            or stat.S_IMODE(confirmed_published_info.st_mode) != 0o770
                            or expected_published_inode
                            != [confirmed_published_info.st_dev, confirmed_published_info.st_ino]
                        ):
                            raise ProjectStoreError(
                                "Published project generation changed before recovery commit."
                            )

                        record["state"] = "committed"
                        record["recovery"] = "completed-after-restart"
                        self._write_publication_journal(transaction_id, record)
                        self._remove_pending_publication(str(record["workspace_id"]), transaction_id)
                        recovered.append(record)
            finally:
                os.close(source_root_fd)
        return recovered

    def publication_status(self, *, transaction_id: str) -> dict[str, object]:
        transaction_id = self._validate_snapshot_id(transaction_id)
        record = self._read_publication_journal(transaction_id)
        if record is None:
            return {"transaction_id": transaction_id, "publication_status": "not_found"}
        return {
            "transaction_id": transaction_id,
            "publication_status": record.get("state"),
            "execution_status": record.get("execution_status"),
            "workspace_id": record.get("workspace_id"),
            "project_id": record.get("project_id"),
            "workspace_digest": record.get("workspace_digest"),
        }

    def publish_workspace(
        self,
        *,
        workspace_id: str,
        project_id: str,
        snapshot_id: str,
        digest: str,
        source_generation: str,
        process_id: str,
        executor_uid: int,
        execution_status: str,
        transaction_id: str,
        workspace_digest: str | None = None,
    ) -> dict[str, object]:
        workspace_id = self._validate_snapshot_id(workspace_id)
        snapshot_id = self._validate_snapshot_id(snapshot_id)
        transaction_id = self._validate_snapshot_id(transaction_id)
        project_id = self._validate_project_id(project_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", process_id):
            raise ValueError("Publication process identity is invalid.")
        if type(executor_uid) is not int or executor_uid <= 0:
            raise ValueError("Publication Executor identity is invalid.")
        if execution_status not in {"completed", "failed", "stopped"}:
            raise PermissionError("Workspace publication requires a terminal Executor process state.")
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or (workspace_digest is not None and not re.fullmatch(r"[0-9a-f]{64}", workspace_digest)):
            raise ValueError("Publication digest is invalid.")
        with self._publication_lock:
            existing = self._read_publication_journal(transaction_id)
            identity = {
                "transaction_id": transaction_id,
                "workspace_id": workspace_id,
                "project_id": project_id,
                "snapshot_id": snapshot_id,
                "digest": digest,
                "source_generation": source_generation,
                "process_id": process_id,
                "executor_uid": executor_uid,
                "execution_status": execution_status,
            }
            if existing is not None:
                if any(existing.get(key) != value for key, value in identity.items()):
                    raise PermissionError("Publication transaction ID was reused with different content.")
                self.recover_publications()
                current = self._read_publication_journal(transaction_id)
                if current is None:
                    raise ProjectStoreError("Publication journal disappeared during recovery.")
                if current.get("state") == "committed":
                    return self.publication_status(transaction_id=transaction_id)
                if current.get("state") == "conflict":
                    return self.publication_status(transaction_id=transaction_id)
                raise ProjectStoreError("Publication transaction is not in a terminal recoverable state.")

            record_path = self.workspace_records_root / f"{workspace_id}.json"
            try:
                workspace_record = self._read_trusted_workspace_record(record_path)
            except ProjectStoreError as exc:
                raise ProjectStoreError(
                    "Workspace ownership record is unavailable or untrusted."
                ) from exc
            expected_record = {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "snapshot_id": snapshot_id,
                "digest": digest,
                "source_generation": source_generation,
                "executor_uid": executor_uid,
                "state": "opened",
            }
            if any(workspace_record.get(key) != value for key, value in expected_record.items()):
                raise PermissionError("Publication request does not match the opened workspace ownership record.")

            workspace_fd = self.open_bound_workspace_fd(
                workspace_id=workspace_id,
                project_id=project_id,
                snapshot_id=snapshot_id,
                digest=digest,
                source_generation=source_generation,
                executor_uid=executor_uid,
            )
            source_root_fd = -1
            source_fd = -1
            stage_fd = -1
            stage_name = f".nexbridge-stage-{transaction_id}"
            marker = self.workspace_records_root / f"{workspace_id}.pending-transaction"
            try:
                workspace_info = os.fstat(workspace_fd)
                workspace_entries, _workspace_bytes = self._scan(workspace_fd, workspace_info.st_dev)
                actual_workspace_digest = hashlib.sha256(self._manifest(workspace_entries)).hexdigest()
                if workspace_digest is not None and actual_workspace_digest != workspace_digest:
                    raise PermissionError("Workspace content digest does not match the publication request.")
                workspace_digest = actual_workspace_digest
                identity["workspace_digest"] = workspace_digest

                source_root_fd = os.open(
                    self.source_root,
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                )
                source_root_info = os.fstat(source_root_fd)
                if (
                    source_root_info.st_gid != self.project_write_gid
                    or not (stat.S_IMODE(source_root_info.st_mode) & 0o020)
                    or not (stat.S_IMODE(source_root_info.st_mode) & 0o010)
                ):
                    raise PermissionError("Project Store source root is not writable by the dedicated project-write group.")
                source_fd, source_device = self._open_source(project_id)
                source_info = os.fstat(source_fd)
                source_entries, _source_bytes = self._scan(source_fd, source_device)
                current_generation = self._source_generation(source_info, source_entries)
                if current_generation != source_generation:
                    conflict = dict(identity)
                    conflict.update({"state": "conflict", "reason": "source-generation-changed"})
                    self._write_publication_journal(transaction_id, conflict)
                    return self.publication_status(transaction_id=transaction_id)

                marker_fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                try:
                    os.write(marker_fd, transaction_id.encode("ascii"))
                    os.fsync(marker_fd)
                finally:
                    os.close(marker_fd)
                copying = dict(identity)
                copying.update({
                    "state": "copying",
                    "stage_name": stage_name,
                    "original_inode": [source_info.st_dev, source_info.st_ino],
                    "created_at_ns": time.time_ns(),
                })
                self._write_publication_journal(transaction_id, copying)

                os.mkdir(stage_name, 0o700, dir_fd=source_root_fd)
                stage_fd = os.open(
                    stage_name,
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=source_root_fd,
                )
                os.fchown(stage_fd, -1, self.project_write_gid)
                os.fchmod(stage_fd, 0o770)
                self._copy_tree(workspace_fd, stage_fd, workspace_info.st_dev, destination_gid=self.project_write_gid)
                stage_entries, _stage_bytes = self._scan(stage_fd, os.fstat(stage_fd).st_dev)
                stage_digest = hashlib.sha256(self._manifest(stage_entries)).hexdigest()
                if stage_digest != workspace_digest:
                    raise ProjectStoreError("Staged publication content digest changed during copy.")
                stage_info = os.fstat(stage_fd)
                prepared = dict(copying)
                prepared.update({
                    "state": "prepared",
                    "stage_inode": [stage_info.st_dev, stage_info.st_ino],
                    "source_inode": [stage_info.st_dev, stage_info.st_ino],
                    "retained_name": f"old-{transaction_id}",
                })
                self._write_publication_journal(transaction_id, prepared)

                latest_entries, _latest_bytes = self._scan(source_fd, source_device)
                latest_generation = self._source_generation(os.fstat(source_fd), latest_entries)
                if latest_generation != source_generation:
                    self._remove_staging(self.source_root / stage_name)
                    self._remove_pending_publication(workspace_id, transaction_id)
                    conflict = dict(identity)
                    conflict.update({"state": "conflict", "reason": "source-generation-changed-before-exchange"})
                    self._write_publication_journal(transaction_id, conflict)
                    return self.publication_status(transaction_id=transaction_id)

                self._exchange_project_directories(source_root_fd, project_id, stage_name)
                os.fsync(source_root_fd)
                swapped = dict(prepared)
                swapped["state"] = "swapped"
                self._write_publication_journal(transaction_id, swapped)

                retained_fd = self._ensure_retained_root(source_root_fd)
                try:
                    os.rename(stage_name, f"old-{transaction_id}", src_dir_fd=source_root_fd, dst_dir_fd=retained_fd)
                    os.fsync(retained_fd)
                finally:
                    os.close(retained_fd)
                os.fsync(source_root_fd)
                committed = dict(swapped)
                committed["state"] = "committed"
                self._write_publication_journal(transaction_id, committed)
                self._remove_pending_publication(workspace_id, transaction_id)
                result = self.publication_status(transaction_id=transaction_id)
                result["execution_status"] = execution_status
                result["publication_status"] = "published"
                result["workspace_retained"] = True
                return result
            except Exception:
                current = self._read_publication_journal(transaction_id)
                state = current.get("state") if current is not None else None
                exchanged = False
                not_exchanged = state == "copying"
                if state == "prepared" and source_root_fd >= 0:
                    try:
                        current_source = os.stat(project_id, dir_fd=source_root_fd, follow_symlinks=False)
                        current_stage = (self.source_root / stage_name).lstat()
                        exchanged = ([current_source.st_dev, current_source.st_ino] == current.get("source_inode") and [current_stage.st_dev, current_stage.st_ino] == current.get("original_inode"))
                        not_exchanged = ([current_source.st_dev, current_source.st_ino] == current.get("original_inode") and [current_stage.st_dev, current_stage.st_ino] == current.get("stage_inode"))
                    except OSError:
                        exchanged = False
                        not_exchanged = False
                if state is None or state == "copying" or (state == "prepared" and not_exchanged):
                    if stage_fd >= 0:
                        os.close(stage_fd)
                        stage_fd = -1
                    stage_path = self.source_root / stage_name
                    if stage_path.exists() and not stage_path.is_symlink():
                        self._remove_staging(stage_path)
                    self._remove_pending_publication(workspace_id, transaction_id)
                    failed = dict(identity)
                    failed.update({"state": "failed", "reason": "publication-operation-failed"})
                    self._write_publication_journal(transaction_id, failed)
                elif state == "prepared" and not exchanged:
                    current["state"] = "needs_review"
                    current["reason"] = "directory-identities-ambiguous-after-error"
                    self._write_publication_journal(transaction_id, current)
                # If exchange occurred, leave the journal and pending marker intact.
                # Startup recovery completes the retained-generation transition.
                raise
            finally:
                if stage_fd >= 0:
                    os.close(stage_fd)
                if source_fd >= 0:
                    os.close(source_fd)
                if source_root_fd >= 0:
                    os.close(source_root_fd)
                os.close(workspace_fd)
