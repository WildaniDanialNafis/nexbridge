from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
from contextlib import closing
import stat
import threading
import time
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pathlib import Path

from .service_runtime import reject_extended_acl

_ALLOWED_OPERATIONS = frozenset({
    "package_script",
    "command_console",
    "bash_script",
    "git_fetch",
    "git_pull",
    "git_push",
    "git_stage",
    "git_commit",
    "git_checkout",
    "stop_process",
    "restart_process",
})

ONE_SHOT_OPERATIONS = frozenset({
    "command_console",
    "bash_script",
    "git_fetch",
    "git_pull",
    "git_push",
    "git_stage",
    "git_commit",
    "git_checkout",
})
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_MAX_ARGV_ITEMS = 256
_MAX_ARG_LENGTH = 16_000
_MAX_TTL_SECONDS = 30.0


def _validate_git_operation_argv(operation: str, argv: list[str]) -> None:
    if operation not in {"git_fetch", "git_pull", "git_push", "git_stage", "git_commit", "git_checkout"}:
        return
    if not isinstance(argv, list) or not argv or Path(argv[0]).name != "git":
        raise ValueError("Operasi Git harus menggunakan executable Git.")
    args = argv[1:]
    branch_pattern = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")

    def valid_branch(value: str) -> bool:
        return (
            isinstance(value, str)
            and bool(branch_pattern.fullmatch(value))
            and not value.startswith(("-", "/"))
            and not value.endswith(("/", ".lock"))
            and "//" not in value
            and ".." not in value.split("/")
            and "@{" not in value
        )

    valid = False
    if operation == "git_fetch":
        valid = args == ["fetch", "--prune", "origin"]
    elif operation == "git_pull":
        valid = len(args) == 4 and args[:3] == ["pull", "--ff-only", "origin"] and valid_branch(args[3])
    elif operation == "git_push":
        valid = len(args) == 3 and args[:2] == ["push", "origin"] and valid_branch(args[2])
    elif operation == "git_stage":
        valid = args == ["add", "--all"]
    elif operation == "git_commit":
        valid = (
            len(args) == 3 and args[:2] == ["commit", "-m"]
            and isinstance(args[2], str) and 1 <= len(args[2].strip()) <= 160
            and "\\n" not in args[2] and "\\r" not in args[2]
        )
    elif operation == "git_checkout":
        valid = len(args) == 2 and args[0] == "switch" and valid_branch(args[1])
    if not valid:
        raise ValueError("Argumen Git tidak cocok dengan operasi yang disetujui.")


def canonical_project_path(project_path: Path, granted_root: Path) -> Path:
    """Resolve one immediate, non-symlink project below an explicit grant root."""
    root_input = Path(granted_root)
    project_input = Path(project_path)
    if root_input.is_symlink() or project_input.is_symlink():
        raise ValueError("Root grant dan proyek tidak boleh berupa symlink.")
    root = root_input.resolve(strict=True)
    project = project_input.resolve(strict=True)
    if not root.is_dir() or not project.is_dir() or project.parent != root:
        raise ValueError("Proyek harus berupa direktori langsung di bawah root grant.")
    package_file = project / "package.json"
    if package_file.is_symlink() or not package_file.is_file():
        raise ValueError("Proyek grant harus memiliki package.json reguler tanpa symlink.")
    return project


def command_digest(
    argv: list[str],
    working_directory: Path,
    *,
    operation: str | None = None,
    _package_manifest_bytes: bytes | None = None,
    _package_manifest_sha256: str | None = None,
) -> str:
    """Hash argv, cwd, and the exact package manifest bytes for package scripts."""
    if not isinstance(argv, list) or not argv or len(argv) > _MAX_ARGV_ITEMS:
        raise ValueError("Argumen eksekusi kosong atau melebihi batas.")
    if any(
        not isinstance(part, str)
        or not part
        or len(part) > _MAX_ARG_LENGTH
        or "\x00" in part
        for part in argv
    ):
        raise ValueError("Argumen eksekusi tidak valid.")
    if sum(len(part.encode("utf-8")) for part in argv) > 48 * 1024:
        raise ValueError("Total ukuran argumen eksekusi melebihi batas.")
    cwd = Path(working_directory).resolve(strict=True)
    if not cwd.is_dir():
        raise ValueError("Working directory bukan direktori.")
    context_sha256 = None
    if operation == "package_script":
        manifest = cwd / "package.json"
        if manifest.is_symlink() or not manifest.is_file():
            raise ValueError("package.json harus berupa file reguler tanpa symlink.")
        if manifest.stat().st_size > 1_048_576:
            raise ValueError("package.json melebihi batas ukuran persetujuan.")
        if _package_manifest_bytes is not None and _package_manifest_sha256 is not None:
            raise ValueError("Berikan manifest bytes atau SHA-256, bukan keduanya.")
        if _package_manifest_sha256 is not None:
            if not isinstance(_package_manifest_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", _package_manifest_sha256):
                raise ValueError("package.json SHA-256 tidak valid.")
            context_sha256 = _package_manifest_sha256
        else:
            manifest_bytes = (
                manifest.read_bytes()
                if _package_manifest_bytes is None
                else _package_manifest_bytes
            )
            if not isinstance(manifest_bytes, bytes) or len(manifest_bytes) > 1_048_576:
                raise ValueError("package.json melebihi batas ukuran persetujuan.")
            context_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    elif _package_manifest_bytes is not None or _package_manifest_sha256 is not None:
        raise ValueError("Manifest context hanya valid untuk package_script.")
    payload = json.dumps(
        {"argv": argv, "cwd": str(cwd), "context_sha256": context_sha256},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()

@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """Validated, immutable description of the exact operation requiring approval."""

    request_id: str
    project_path: str
    operation: str
    command_sha256: str
    project_id: str | None = None
    snapshot_id: str | None = None
    snapshot_digest: str | None = None
    source_generation: str | None = None

    @classmethod
    def create(
        cls,
        *,
        request_id: str,
        project_path: Path,
        granted_root: Path,
        operation: str,
        argv: list[str],
        working_directory: Path,
        package_manifest_sha256: str | None = None,
        snapshot_id: str | None = None,
        snapshot_digest: str | None = None,
        source_generation: str | None = None,
    ) -> "ApprovalRequest":
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID tidak valid.")
        if not isinstance(operation, str) or operation not in _ALLOWED_OPERATIONS:
            raise ValueError("Operasi tidak termasuk allowlist persetujuan.")
        _validate_git_operation_argv(operation, argv)
        snapshot_values = (snapshot_id, snapshot_digest, source_generation)
        if any(value is not None for value in snapshot_values):
            if not all(isinstance(value, str) for value in snapshot_values):
                raise ValueError("Snapshot approval identity must be supplied as a complete tuple.")
            if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", snapshot_id):
                raise ValueError("Snapshot ID is invalid.")
            if not re.fullmatch(r"[a-f0-9]{64}", snapshot_digest):
                raise ValueError("Snapshot digest is invalid.")
            if not re.fullmatch(r"[a-f0-9]{64}", source_generation):
                raise ValueError("Source generation is invalid.")
        if operation == "package_script" and not all(isinstance(value, str) for value in snapshot_values):
            raise ValueError("Package script approval requires an immutable snapshot identity.")
        if operation != "package_script" and any(value is not None for value in snapshot_values):
            raise ValueError("Snapshot identity is only valid for package_script.")
        project = canonical_project_path(project_path, granted_root)
        if operation == "package_script" and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", project.name):
            raise ValueError("Package script project ID is invalid.")
        cwd = Path(working_directory).resolve(strict=True)
        if cwd != project:
            raise ValueError("Working directory harus tepat di root proyek yang diminta.")
        return cls(
            request_id=request_id,
            project_path=str(project),
            operation=operation,
            command_sha256=command_digest(
                argv,
                cwd,
                operation=operation,
                _package_manifest_sha256=package_manifest_sha256,
            ),
            project_id=project.name if operation == "package_script" else None,
            snapshot_id=snapshot_id,
            snapshot_digest=snapshot_digest,
            source_generation=source_generation,
        )

    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "request_id": self.request_id,
                "project_path": self.project_path,
                "operation": self.operation,
                "command_sha256": self.command_sha256,
                "project_id": self.project_id,
                "snapshot_id": self.snapshot_id,
                "snapshot_digest": self.snapshot_digest,
                "source_generation": self.source_generation,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class WorkspaceApprovalRequest:
    """Path-free package-script approval identity for the isolated Executor."""

    request_id: str
    operation: str
    command_sha256: str
    project_id: str
    snapshot_id: str
    snapshot_digest: str
    source_generation: str
    workspace_id: str

    @classmethod
    def create(
        cls,
        *,
        request_id: str,
        argv: list[str],
        project_id: str,
        snapshot_id: str,
        snapshot_digest: str,
        source_generation: str,
        workspace_id: str,
        package_manifest_sha256: str,
    ) -> "WorkspaceApprovalRequest":
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID tidak valid.")
        if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", project_id):
            raise ValueError("Project ID tidak valid.")
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", snapshot_id):
            raise ValueError("Snapshot ID tidak valid.")
        if not isinstance(workspace_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
            raise ValueError("Workspace ID tidak valid.")
        for value, label in ((snapshot_digest, "Snapshot digest"), (source_generation, "Source generation"), (package_manifest_sha256, "package.json digest")):
            if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
                raise ValueError(f"{label} tidak valid.")
        if (
            not isinstance(argv, list) or len(argv) != 3
            or not isinstance(argv[0], str) or not Path(argv[0]).is_absolute()
            or Path(argv[0]).name not in {"npm", "pnpm", "yarn", "bun"}
            or argv[1] != "run" or not isinstance(argv[2], str)
            or not re.fullmatch(r"[A-Za-z0-9:_-]{1,80}", argv[2])
        ):
            raise ValueError("Argumen package script tidak valid.")
        digest = hashlib.sha256(json.dumps(
            {"argv": argv, "operation": "package_script", "package_manifest_sha256": package_manifest_sha256},
            ensure_ascii=False, separators=(",", ":"), sort_keys=True,
        ).encode("utf-8")).hexdigest()
        return cls(request_id, "package_script", digest, project_id, snapshot_id, snapshot_digest, source_generation, workspace_id)

    @classmethod
    def create_git_operation(
        cls,
        *,
        request_id: str,
        argv: list[str],
        project_id: str,
        snapshot_id: str,
        snapshot_digest: str,
        source_generation: str,
        workspace_id: str,
        process_id: str,
    ) -> "WorkspaceApprovalRequest":
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID tidak valid.")
        if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", project_id):
            raise ValueError("Project ID tidak valid.")
        if not isinstance(snapshot_id, str) or not _OPAQUE_ID.fullmatch(snapshot_id):
            raise ValueError("Snapshot ID tidak valid.")
        if not isinstance(workspace_id, str) or not _OPAQUE_ID.fullmatch(workspace_id):
            raise ValueError("Workspace ID tidak valid.")
        if not isinstance(process_id, str) or not _OPAQUE_ID.fullmatch(process_id):
            raise ValueError("Process ID tidak valid.")
        for value, label in ((snapshot_digest, "Snapshot digest"), (source_generation, "Source generation")):
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise ValueError(f"{label} tidak valid.")
        if (
            not isinstance(argv, list)
            or len(argv) != 4
            or not isinstance(argv[0], str)
            or not Path(argv[0]).is_absolute()
            or Path(argv[0]).name != "git"
            or argv[1:3] != ["add", "--"]
            or not isinstance(argv[3], str)
            or not argv[3]
            or len(argv[3]) > 256
            or Path(argv[3]).is_absolute()
            or "\\" in argv[3]
            or "\x00" in argv[3]
            or any(part in {"", ".", ".."} for part in argv[3].split("/"))
        ):
            raise ValueError("Git approval only accepts git add -- <safe-relative-path>.")
        digest = hashlib.sha256(json.dumps(
            {"argv": argv, "operation": "git_operation", "process_id": process_id},
            ensure_ascii=True, separators=(",", ":"), sort_keys=True,
        ).encode("utf-8")).hexdigest()
        return cls(
            request_id, "git_operation", digest, project_id, snapshot_id,
            snapshot_digest, source_generation, workspace_id,
        )

    @classmethod
    def create_process_stop(
        cls,
        *,
        request_id: str,
        project_id: str,
        snapshot_id: str,
        snapshot_digest: str,
        source_generation: str,
        workspace_id: str,
        process_id: str,
    ) -> "WorkspaceApprovalRequest":
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID tidak valid.")
        if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", project_id):
            raise ValueError("Project ID tidak valid.")
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", snapshot_id):
            raise ValueError("Snapshot ID tidak valid.")
        if not isinstance(workspace_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workspace_id):
            raise ValueError("Workspace ID tidak valid.")
        for value, label in ((snapshot_digest, "Snapshot digest"), (source_generation, "Source generation")):
            if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
                raise ValueError(f"{label} tidak valid.")
        if not isinstance(process_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", process_id):
            raise ValueError("Process ID tidak valid.")
        digest = hashlib.sha256(json.dumps(
            {"operation": "stop_process", "process_id": process_id},
            ensure_ascii=True, separators=(",", ":"), sort_keys=True,
        ).encode("utf-8")).hexdigest()
        return cls(
            request_id, "stop_process", digest, project_id, snapshot_id,
            snapshot_digest, source_generation, workspace_id,
        )

    def fingerprint(self) -> str:
        payload = json.dumps({
            "request_id": self.request_id, "operation": self.operation,
            "command_sha256": self.command_sha256, "project_id": self.project_id,
            "snapshot_id": self.snapshot_id, "snapshot_digest": self.snapshot_digest,
            "source_generation": self.source_generation, "workspace_id": self.workspace_id,
        }, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class _Grant:
    fingerprint: str
    expires_at: float


class OneTimeGrantRegistry:
    """Executor-local, in-memory grant registry; deliberately not a transport/API.

    Keep this registry inside the future executor trust boundary. Never expose
    issued grant handles to the relay-facing Agent or dashboard.
    """

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self._grants: dict[str, _Grant] = {}
        self._lock = threading.Lock()

    def issue(self, request: ApprovalRequest, *, ttl_seconds: float = 15.0) -> str:
        if not 0 < ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("Masa berlaku grant harus lebih dari 0 dan maksimal 30 detik.")
        handle = secrets.token_urlsafe(32)
        grant = _Grant(request.fingerprint(), self._clock() + ttl_seconds)
        with self._lock:
            self._grants[handle] = grant
        return handle

    def consume(self, handle: str, request: ApprovalRequest) -> bool:
        if not isinstance(handle, str) or not handle:
            return False
        with self._lock:
            grant = self._grants.pop(handle, None)
        if grant is None or self._clock() >= grant.expires_at:
            return False
        return secrets.compare_digest(grant.fingerprint, request.fingerprint())


@dataclass(frozen=True, slots=True)
class SignedApprovalGrant:
    """Opaque broker-to-executor envelope; never return this value to the relay Agent."""
    token: str


class HMACGrantAuthority:
    """Short-lived request-bound grants shared only by broker and executor.

    The secret must never be readable by the relay-facing Agent or dashboard.
    Each executor process must use a fresh, unpredictable instance identifier.
    """

    _MAX_TOKEN_BYTES = 8192
    _MAX_PAYLOAD_BYTES = 6144
    _MAX_REPLAY_ENTRIES = 10_000
    _SIGNATURE_SIZE = hashlib.sha256().digest_size

    def __init__(
        self,
        secret: bytes,
        executor_instance_id: str,
        *,
        clock=time.time,
        consumed_store_path: Path | None = None,
    ) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("Kunci grant harus minimal 32 byte.")
        if (
            not isinstance(executor_instance_id, str)
            or not executor_instance_id
            or len(executor_instance_id) > 128
        ):
            raise ValueError("Identitas instance executor tidak valid.")
        self._secret = secret
        self._instance_id = executor_instance_id
        self._clock = clock
        self._consumed: dict[str, float] = {}
        self._lock = threading.Lock()
        self._consumed_store_path = self._prepare_consumed_store(consumed_store_path) if consumed_store_path is not None else None

    @staticmethod
    def _prepare_consumed_store(path: Path) -> Path:
        target = Path(path)
        if not target.is_absolute() or target.is_symlink():
            raise ValueError("Replay database path must be absolute and must not be a symlink.")
        parent = target.parent
        reject_extended_acl(parent, "Executor replay directory")
        parent_info = parent.lstat()
        if (
            not stat.S_ISDIR(parent_info.st_mode)
            or parent_info.st_uid != os.geteuid()
            or stat.S_IMODE(parent_info.st_mode) != 0o700
        ):
            raise PermissionError("Replay database directory must be private and owned by the Executor UID.")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(target, flags | os.O_EXCL, 0o600)
        except FileExistsError:
            descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            info = os.fstat(descriptor)
            reject_extended_acl(target, "Executor replay database")
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
            ):
                raise PermissionError("Replay database must be a private regular file owned by the Executor UID.")
        finally:
            os.close(descriptor)
        try:
            with closing(sqlite3.connect(str(target), timeout=5, isolation_level=None)) as database, database:
                database.execute("PRAGMA journal_mode=DELETE")
                database.execute("PRAGMA synchronous=FULL")
                database.execute(
                    "CREATE TABLE IF NOT EXISTS consumed_grants ("
                    "nonce TEXT PRIMARY KEY, expires_at REAL NOT NULL"
                    ") WITHOUT ROWID"
                )
        except sqlite3.Error as exc:
            raise RuntimeError("Could not initialize persistent grant replay storage.") from exc
        return target

    def _consume_nonce(self, nonce: str, expires_at: float, now: float) -> bool:
        if self._consumed_store_path is None:
            self._consumed = {
                key: expiry for key, expiry in self._consumed.items() if expiry > now
            }
            if nonce in self._consumed or len(self._consumed) >= self._MAX_REPLAY_ENTRIES:
                return False
            self._consumed[nonce] = expires_at
            return True
        try:
            with closing(sqlite3.connect(
                str(self._consumed_store_path), timeout=5, isolation_level=None
            )) as database, database:
                database.execute("BEGIN IMMEDIATE")
                database.execute("DELETE FROM consumed_grants WHERE expires_at <= ?", (now,))
                (count,) = database.execute("SELECT COUNT(*) FROM consumed_grants").fetchone()
                if count >= self._MAX_REPLAY_ENTRIES:
                    database.execute("ROLLBACK")
                    return False
                database.execute(
                    "INSERT INTO consumed_grants (nonce, expires_at) VALUES (?, ?)",
                    (nonce, expires_at),
                )
                database.execute("COMMIT")
            return True
        except sqlite3.IntegrityError:
            return False
        except sqlite3.Error:
            return False

    def issue(self, request: ApprovalRequest | WorkspaceApprovalRequest, *, ttl_seconds: float = 15.0) -> SignedApprovalGrant:
        if not isinstance(request, (ApprovalRequest, WorkspaceApprovalRequest)):
            raise TypeError("Approval request tidak valid.")
        if isinstance(request, WorkspaceApprovalRequest):
            if request.operation not in {"package_script", "stop_process", "git_operation"}:
                raise ValueError("Workspace approval operation is not supported.")
            if (
                not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", request.project_id)
                or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", request.snapshot_id)
                or not re.fullmatch(r"[a-f0-9]{64}", request.snapshot_digest)
                or not re.fullmatch(r"[a-f0-9]{64}", request.source_generation)
                or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", request.workspace_id)
                or not re.fullmatch(r"[a-f0-9]{64}", request.command_sha256)
            ):
                raise ValueError("Workspace approval identity is invalid.")
        else:
            if request.operation == "package_script" and (
                request.project_id != Path(request.project_path).name
                or not isinstance(request.snapshot_id, str)
                or not isinstance(request.snapshot_digest, str)
                or not isinstance(request.source_generation, str)
            ):
                raise ValueError("Package script grant requires a complete Project Store snapshot identity.")
            if request.operation != "package_script" and any(
                value is not None
                for value in (request.project_id, request.snapshot_id, request.snapshot_digest, request.source_generation)
            ):
                raise ValueError("Snapshot claims are only valid for package_script grants.")
        if (
            type(ttl_seconds) not in (int, float)
            or not math.isfinite(ttl_seconds)
            or not 0 < ttl_seconds <= _MAX_TTL_SECONDS
        ):
            raise ValueError("Masa berlaku grant harus lebih dari 0 dan maksimal 30 detik.")
        now = self._clock()
        if not math.isfinite(now):
            raise RuntimeError("Clock broker tidak valid.")
        if isinstance(request, WorkspaceApprovalRequest):
            request_claims = {
                "request_id": request.request_id, "operation": request.operation,
                "command_sha256": request.command_sha256, "project_id": request.project_id,
                "snapshot_id": request.snapshot_id, "snapshot_digest": request.snapshot_digest,
                "source_generation": request.source_generation, "workspace_id": request.workspace_id,
            }
            identity_type = "workspace"
        else:
            request_claims = {
                "request_id": request.request_id, "project_path": request.project_path,
                "operation": request.operation, "command_sha256": request.command_sha256,
                "project_id": request.project_id, "snapshot_id": request.snapshot_id,
                "snapshot_digest": request.snapshot_digest, "source_generation": request.source_generation,
            }
            identity_type = "legacy"
        claims = {
            "v": 2, "instance": self._instance_id, "nonce": secrets.token_urlsafe(23),
            "identity_type": identity_type, "request": request_claims,
            "issued_at": now, "expires_at": now + ttl_seconds,
        }
        payload = json.dumps(
            claims, separators=(",", ":"), sort_keys=True, allow_nan=False
        ).encode("utf-8")
        signature = self._sign_payload(payload)
        token = (
            base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
            + "."
            + base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
        )
        if len(token) > self._MAX_TOKEN_BYTES:
            raise ValueError("Grant melebihi batas ukuran.")
        return SignedApprovalGrant(token)

    def _sign_payload(self, payload: bytes) -> bytes:
        return hmac.new(self._secret, payload, hashlib.sha256).digest()

    def _verify_signature(self, signature: bytes, payload: bytes) -> bool:
        expected = hmac.new(self._secret, payload, hashlib.sha256).digest()
        return hmac.compare_digest(signature, expected)

    @staticmethod
    def _decode_segment(value: str) -> bytes:
        if not value or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError("Segmen grant tidak valid.")
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
        # Reject non-canonical encodings: permissive base64 decoders can map
        # multiple final-character values to the same bytes when unused pad
        # bits differ. Accepting aliases weakens token tamper detection.
        canonical = base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii")
        if not hmac.compare_digest(value, canonical):
            raise ValueError("Segmen grant bukan encoding base64url kanonis.")
        return decoded

    @staticmethod
    def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Grant memiliki key JSON duplikat.")
            result[key] = value
        return result

    def consume(self, grant: SignedApprovalGrant, request: ApprovalRequest) -> bool:
        if (
            not isinstance(grant, SignedApprovalGrant)
            or not isinstance(grant.token, str)
            or len(grant.token) > self._MAX_TOKEN_BYTES
            or not isinstance(request, (ApprovalRequest, WorkspaceApprovalRequest))
        ):
            return False
        try:
            encoded_payload, separator, encoded_signature = grant.token.partition(".")
            if not separator or "." in encoded_signature:
                return False
            payload = self._decode_segment(encoded_payload)
            signature = self._decode_segment(encoded_signature)
            if len(payload) > self._MAX_PAYLOAD_BYTES or len(signature) != self._SIGNATURE_SIZE:
                return False
            claims = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=self._reject_duplicate_keys,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
            )
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return False

        if not self._verify_signature(signature, payload):
            return False
        required_claims = {"v", "instance", "nonce", "identity_type", "request", "issued_at", "expires_at"}
        if (
            not isinstance(claims, dict)
            or set(claims) != required_claims
            or type(claims.get("v")) is not int
            or claims["v"] != 2
            or claims.get("instance") != self._instance_id
        ):
            return False

        issued_at, expires_at, nonce = (
            claims.get("issued_at"),
            claims.get("expires_at"),
            claims.get("nonce"),
        )
        if (
            type(issued_at) not in (int, float)
            or type(expires_at) not in (int, float)
            or not math.isfinite(issued_at)
            or not math.isfinite(expires_at)
            or not isinstance(nonce, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{31,128}", nonce)
        ):
            return False
        now = self._clock()
        if (
            not math.isfinite(now)
            or issued_at > now
            or expires_at <= now
            or expires_at <= issued_at
            or expires_at - issued_at > _MAX_TTL_SECONDS
        ):
            return False

        if isinstance(request, WorkspaceApprovalRequest):
            expected_request = {
                "request_id": request.request_id, "operation": request.operation,
                "command_sha256": request.command_sha256, "project_id": request.project_id,
                "snapshot_id": request.snapshot_id, "snapshot_digest": request.snapshot_digest,
                "source_generation": request.source_generation, "workspace_id": request.workspace_id,
            }
            expected_identity_type = "workspace"
        else:
            expected_request = {
                "request_id": request.request_id, "project_path": request.project_path,
                "operation": request.operation, "command_sha256": request.command_sha256,
                "project_id": request.project_id, "snapshot_id": request.snapshot_id,
                "snapshot_digest": request.snapshot_digest, "source_generation": request.source_generation,
            }
            expected_identity_type = "legacy"
        if claims.get("identity_type") != expected_identity_type or claims.get("request") != expected_request:
            return False

        with self._lock:
            return self._consume_nonce(nonce, expires_at, now)


class Ed25519GrantSigner(HMACGrantAuthority):
    """Broker-only Ed25519 grant issuer; private key material never leaves Broker."""

    _SIGNATURE_SIZE = 64

    def __init__(self, private_key_bytes: bytes, executor_instance_id: str, *, clock=time.time):
        if not isinstance(private_key_bytes, bytes) or len(private_key_bytes) != 32:
            raise ValueError("Ed25519 private key must be exactly 32 raw bytes.")
        self._private_key = Ed25519PrivateKey.from_private_bytes(private_key_bytes)
        super().__init__(secrets.token_bytes(32), executor_instance_id, clock=clock)

    def _sign_payload(self, payload: bytes) -> bytes:
        return self._private_key.sign(payload)

    def _verify_signature(self, signature: bytes, payload: bytes) -> bool:
        return False

    def consume(self, grant: SignedApprovalGrant, request: ApprovalRequest) -> bool:
        raise RuntimeError("Broker signing authority cannot consume Executor grants.")


class Ed25519GrantVerifier(HMACGrantAuthority):
    """Executor-only Ed25519 verifier; it contains no signing private key."""

    _SIGNATURE_SIZE = 64

    def __init__(self, public_key_bytes: bytes, executor_instance_id: str, *, clock=time.time, consumed_store_path: Path | None = None):
        if not isinstance(public_key_bytes, bytes) or len(public_key_bytes) != 32:
            raise ValueError("Ed25519 public key must be exactly 32 raw bytes.")
        self._public_key = Ed25519PublicKey.from_public_bytes(public_key_bytes)
        super().__init__(secrets.token_bytes(32), executor_instance_id, clock=clock, consumed_store_path=consumed_store_path)

    def issue(self, request: ApprovalRequest, *, ttl_seconds: float = 15.0) -> SignedApprovalGrant:
        raise RuntimeError("Executor verification authority cannot issue approval grants.")

    def _verify_signature(self, signature: bytes, payload: bytes) -> bool:
        try:
            self._public_key.verify(signature, payload)
            return True
        except InvalidSignature:
            return False

    def _sign_payload(self, payload: bytes) -> bytes:
        raise RuntimeError("Executor verification authority has no signing key.")
