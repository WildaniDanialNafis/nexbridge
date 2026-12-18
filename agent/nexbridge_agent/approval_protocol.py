from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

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
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_MAX_ARGV_ITEMS = 256
_MAX_ARG_LENGTH = 16_000
_MAX_TTL_SECONDS = 30.0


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
        raise ValueError("Proyek grant harus memiliki package.json reguler.")
    return project


def command_digest(argv: list[str], working_directory: Path) -> str:
    """Hash the exact executable argument vector and canonical working directory."""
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
    payload = json.dumps(
        {"argv": argv, "cwd": str(cwd)},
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
    ) -> "ApprovalRequest":
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID tidak valid.")
        if not isinstance(operation, str) or operation not in _ALLOWED_OPERATIONS:
            raise ValueError("Operasi tidak termasuk allowlist persetujuan.")
        project = canonical_project_path(project_path, granted_root)
        cwd = Path(working_directory).resolve(strict=True)
        if cwd != project:
            raise ValueError("Working directory harus tepat di root proyek yang diminta.")
        return cls(
            request_id=request_id,
            project_path=str(project),
            operation=operation,
            command_sha256=command_digest(argv, cwd),
        )

    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "request_id": self.request_id,
                "project_path": self.project_path,
                "operation": self.operation,
                "command_sha256": self.command_sha256,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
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
    """Short-lived request-bound grants signed by the broker and consumed by executor.

    The HMAC key must be provisioned only to the owner broker and isolated
    executor. It must never be readable by the relay-facing Agent or dashboard.
    """
    def __init__(self, secret: bytes, executor_instance_id: str, *, clock=time.time) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("Kunci grant harus minimal 32 byte.")
        if not isinstance(executor_instance_id, str) or not executor_instance_id or len(executor_instance_id) > 128:
            raise ValueError("Identitas instance executor tidak valid.")
        self._secret = secret
        self._instance_id = executor_instance_id
        self._clock = clock
        self._consumed: dict[str, float] = {}
        self._lock = threading.Lock()

    def issue(self, request: ApprovalRequest, *, ttl_seconds: float = 15.0) -> SignedApprovalGrant:
        if not 0 < ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("Masa berlaku grant harus lebih dari 0 dan maksimal 30 detik.")
        now = self._clock()
        claims = {
            "v": 1,
            "instance": self._instance_id,
            "nonce": secrets.token_urlsafe(24),
            "request": {
                "request_id": request.request_id,
                "project_path": request.project_path,
                "operation": request.operation,
                "command_sha256": request.command_sha256,
            },
            "issued_at": now,
            "expires_at": now + ttl_seconds,
        }
        payload = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
        signature = hmac.new(self._secret, payload, hashlib.sha256).digest()
        token = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii") + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
        return SignedApprovalGrant(token)

    def consume(self, grant: SignedApprovalGrant, request: ApprovalRequest) -> bool:
        if not isinstance(grant, SignedApprovalGrant) or not isinstance(grant.token, str) or len(grant.token) > 8192:
            return False
        try:
            encoded_payload, encoded_signature = grant.token.split(".", 1)
            payload = base64.urlsafe_b64decode(encoded_payload + "=" * (-len(encoded_payload) % 4))
            signature = base64.urlsafe_b64decode(encoded_signature + "=" * (-len(encoded_signature) % 4))
            claims = json.loads(payload)
        except (ValueError, TypeError, json.JSONDecodeError):
            return False
        expected = hmac.new(self._secret, payload, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            return False
        if not isinstance(claims, dict) or claims.get("v") != 1 or claims.get("instance") != self._instance_id:
            return False
        issued_at, expires_at, nonce = claims.get("issued_at"), claims.get("expires_at"), claims.get("nonce")
        if not isinstance(issued_at, (int, float)) or not isinstance(expires_at, (int, float)) or not isinstance(nonce, str):
            return False
        now = self._clock()
        if issued_at > now or expires_at <= now or expires_at - issued_at > _MAX_TTL_SECONDS or not nonce:
            return False
        expected_request = {
            "request_id": request.request_id,
            "project_path": request.project_path,
            "operation": request.operation,
            "command_sha256": request.command_sha256,
        }
        if claims.get("request") != expected_request:
            return False
        with self._lock:
            self._consumed = {key: expiry for key, expiry in self._consumed.items() if expiry > now}
            if nonce in self._consumed:
                return False
            self._consumed[nonce] = expires_at
        return True
