from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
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
    """Filesystem snapshot/workspace primitives for the trusted Project Store.

    This module deliberately does not expose source paths to the Executor and
    does not implement publication. The service boundary, authenticated IPC,
    OS identity separation, durable transaction journal and atomic publisher
    must be supplied before production use.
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

    @staticmethod
    def _remove_staging(path: Path) -> None:
        if not path.exists():
            return
        for current, directories, files in os.walk(path, topdown=False, followlinks=False):
            current_path = Path(current)
            for name in files:
                target = current_path / name
                if not target.is_symlink():
                    try:
                        target.chmod(0o600)
                    except OSError:
                        pass
            for name in directories:
                target = current_path / name
                if not target.is_symlink():
                    try:
                        target.chmod(0o700)
                    except OSError:
                        pass
            try:
                current_path.chmod(0o700)
            except OSError:
                pass
        shutil.rmtree(path)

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
                    os.fchmod(dst_child, 0o2770 if destination_gid is not None else 0o555)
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
        info = metadata_path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o400
        ):
            raise ProjectStoreError("Snapshot metadata is not immutable.")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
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
            if (
                actual_digest != digest
                or metadata.get("file_count") != len(entries)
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
        info = metadata_path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o400:
            raise ProjectStoreError("Snapshot metadata is not a private immutable regular file.")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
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
        """Materialize a workspace and persist its trusted ownership binding.

        The returned object contains no filesystem path. The workspace remains
        beneath the Project Store's private root until a separately verified
        per-process access mechanism is implemented.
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
        try:
            info = metadata_path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o400
            ):
                raise ProjectStoreError("Snapshot metadata is not immutable.")
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProjectStoreError("Approved snapshot metadata is unavailable.") from exc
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
            descriptor = os.open(
                workspace_id,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                dir_fd=parent_fd,
            )
        finally:
            os.close(parent_fd)
        info = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(info.st_mode)
            or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)
            or info.st_uid != os.geteuid()
            or info.st_gid != self.workspace_gid
            or stat.S_IMODE(info.st_mode) != 0o770
        ):
            os.close(descriptor)
            raise ProjectStoreError("Workspace directory ownership or group access is not trusted.")
        try:
            if record["state"] == "created":
                updated = dict(record)
                updated["state"] = "opened"
                temporary = self.workspace_records_root / f".{workspace_id}.{secrets.token_hex(8)}.tmp"
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                try:
                    encoded = json.dumps(updated, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    view = memoryview(encoded)
                    while view:
                        written = os.write(descriptor, view)
                        view = view[written:]
                    os.fsync(descriptor)
                    os.fchmod(descriptor, 0o400)
                finally:
                    os.close(descriptor)
                os.replace(temporary, record_path)
                records_fd = os.open(self.workspace_records_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
                try:
                    os.fsync(records_fd)
                finally:
                    os.close(records_fd)
    
        except Exception:
            os.close(descriptor)
            raise
        return descriptor

    def _release_bound_workspace_unlocked(self, *, workspace_id: str, executor_uid: int) -> bool:
        """Release only a workspace assigned to the authenticated Executor UID."""
        workspace_id = self._validate_snapshot_id(workspace_id)
        if type(executor_uid) is not int or executor_uid <= 0:
            raise ValueError("Workspace Executor identity is invalid.")
        record_path = self.workspace_records_root / f"{workspace_id}.json"
        try:
            info = record_path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o400
            ):
                raise ProjectStoreError("Workspace ownership record is not immutable.")
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except (OSError, json.JSONDecodeError) as exc:
            raise ProjectStoreError("Workspace ownership record is unavailable.") from exc
        if (
            record.get("version") != 1
            or record.get("workspace_id") != workspace_id
            or record.get("state") not in {"created", "opened"}
            or type(record.get("executor_uid")) is not int
        ):
            raise ProjectStoreError("Workspace ownership record is invalid.")
        if record["executor_uid"] != executor_uid:
            raise PermissionError("Workspace is not assigned to this Executor identity.")

        workspace_path = self.workspaces_root / workspace_id
        pending_transaction = self.workspace_records_root / f"{workspace_id}.pending-transaction"
        if pending_transaction.exists() or pending_transaction.is_symlink():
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
                info = record_path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o400:
                    raise ProjectStoreError("Workspace ownership record is not immutable.")
                record = json.loads(record_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return False
            except (OSError, json.JSONDecodeError) as exc:
                raise ProjectStoreError("Workspace ownership record is unavailable.") from exc
            if record.get("workspace_id") != workspace_id or record.get("state") != "created" or record.get("project_id") not in allowed_projects:
                raise PermissionError("Broker may abort only its allowlisted workspace before Executor opens it.")
            executor_uid = record.get("executor_uid")
            if type(executor_uid) is not int or executor_uid <= 0:
                raise ProjectStoreError("Workspace Executor identity is invalid.")
            return self._release_bound_workspace_unlocked(
                workspace_id=workspace_id,
                executor_uid=executor_uid,
            )
