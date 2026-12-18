from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .project_snapshot import compute_project_snapshot_sha256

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
        manifest_bytes = (
            manifest.read_bytes()
            if _package_manifest_bytes is None
            else _package_manifest_bytes
        )
        if not isinstance(manifest_bytes, bytes) or len(manifest_bytes) > 1_048_576:
            raise ValueError("package.json melebihi batas ukuran persetujuan.")
        context_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    elif _package_manifest_bytes is not None:
        raise ValueError("Manifest bytes hanya valid untuk package_script.")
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
    project_snapshot_sha256: str | None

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
        project_snapshot_sha256: str | None = None,
    ) -> "ApprovalRequest":
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID tidak valid.")
        if not isinstance(operation, str) or operation not in _ALLOWED_OPERATIONS:
            raise ValueError("Operasi tidak termasuk allowlist persetujuan.")
        _validate_git_operation_argv(operation, argv)
        project = canonical_project_path(project_path, granted_root)
        cwd = Path(working_directory).resolve(strict=True)
        if cwd != project:
            raise ValueError("Working directory harus tepat di root proyek yang diminta.")
        snapshot_sha256 = (
            None if operation == "stop_process"
            else compute_project_snapshot_sha256(project)
        )
        if project_snapshot_sha256 is not None and project_snapshot_sha256 != snapshot_sha256:
            raise PermissionError("Project snapshot changed or does not match the owner-approved digest.")
        if operation == "stop_process" and project_snapshot_sha256 is not None:
            raise ValueError("Stop requests must not carry a new project snapshot.")
        return cls(
            request_id=request_id,
            project_path=str(project),
            operation=operation,
            command_sha256=command_digest(argv, cwd, operation=operation),
            project_snapshot_sha256=snapshot_sha256,
        )

    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "request_id": self.request_id,
                "project_path": self.project_path,
                "operation": self.operation,
                "command_sha256": self.command_sha256,
                "project_snapshot_sha256": self.project_snapshot_sha256,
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


class _SignedGrantAuthority:
    """Short-lived request-bound grants shared only by broker and executor.

    The secret must never be readable by the relay-facing Agent or dashboard.
    Each executor process must use a fresh, unpredictable instance identifier.
    """

    _MAX_TOKEN_BYTES = 8192
    _MAX_PAYLOAD_BYTES = 6144
    _MAX_REPLAY_ENTRIES = 10_000

    def __init__(self, signer, verifier, executor_instance_id: str, *, clock=time.time) -> None:
        if signer is not None and not callable(signer):
            raise ValueError("Grant signer is invalid.")
        if not callable(verifier):
            raise ValueError("Grant verifier is invalid.")
        if (
            not isinstance(executor_instance_id, str)
            or not executor_instance_id
            or len(executor_instance_id) > 128
        ):
            raise ValueError("Identitas instance executor tidak valid.")
        self._signer = signer
        self._verifier = verifier
        self._instance_id = executor_instance_id
        self._clock = clock
        self._consumed: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def executor_instance_id(self) -> str:
        return self._instance_id

    def issue(self, request: ApprovalRequest, *, ttl_seconds: float = 15.0) -> SignedApprovalGrant:
        if not isinstance(request, ApprovalRequest):
            raise TypeError("Approval request tidak valid.")
        if (
            type(ttl_seconds) not in (int, float)
            or not math.isfinite(ttl_seconds)
            or not 0 < ttl_seconds <= _MAX_TTL_SECONDS
        ):
            raise ValueError("Masa berlaku grant harus lebih dari 0 dan maksimal 30 detik.")
        now = self._clock()
        if not math.isfinite(now):
            raise RuntimeError("Clock broker tidak valid.")
        claims = {
            "v": 1,
            "instance": self._instance_id,
            "nonce": secrets.token_urlsafe(24),
            "request": {
                "request_id": request.request_id,
                "project_path": request.project_path,
                "operation": request.operation,
                "command_sha256": request.command_sha256,
                "project_snapshot_sha256": request.project_snapshot_sha256,
            },
            "issued_at": now,
            "expires_at": now + ttl_seconds,
        }
        payload = json.dumps(
            claims, separators=(",", ":"), sort_keys=True, allow_nan=False
        ).encode("utf-8")
        if self._signer is None:
            raise RuntimeError("This grant authority is verify-only.")
        signature = self._signer(payload)
        token = (
            base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
            + "."
            + base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
        )
        if len(token) > self._MAX_TOKEN_BYTES:
            raise ValueError("Grant melebihi batas ukuran.")
        return SignedApprovalGrant(token)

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
            or not isinstance(request, ApprovalRequest)
        ):
            return False
        try:
            encoded_payload, separator, encoded_signature = grant.token.partition(".")
            if not separator or "." in encoded_signature:
                return False
            payload = self._decode_segment(encoded_payload)
            signature = self._decode_segment(encoded_signature)
            if len(payload) > self._MAX_PAYLOAD_BYTES or not self._verifier(payload, signature):
                return False
            claims = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=self._reject_duplicate_keys,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
            )
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return False

        required_claims = {"v", "instance", "nonce", "request", "issued_at", "expires_at"}
        if (
            not isinstance(claims, dict)
            or set(claims) != required_claims
            or type(claims.get("v")) is not int
            or claims["v"] != 1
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
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", nonce)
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

        expected_request = {
            "request_id": request.request_id,
            "project_path": request.project_path,
            "operation": request.operation,
            "command_sha256": request.command_sha256,
            "project_snapshot_sha256": request.project_snapshot_sha256,
        }
        if claims.get("request") != expected_request:
            return False

        with self._lock:
            self._consumed = {
                key: expiry for key, expiry in self._consumed.items() if expiry > now
            }
            if nonce in self._consumed or len(self._consumed) >= self._MAX_REPLAY_ENTRIES:
                return False
            self._consumed[nonce] = expires_at
        return True


class HMACGrantAuthority(_SignedGrantAuthority):
    """Legacy symmetric signer retained for compatibility tests only.

    Production Broker/Executor entrypoints use Ed25519 so executable children
    sharing the Executor UID never receive access to a signing secret.
    """

    def __init__(self, secret: bytes, executor_instance_id: str, *, clock=time.time) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("Kunci grant harus minimal 32 byte.")
        self._secret = secret
        super().__init__(
            signer=lambda payload: hmac.new(secret, payload, hashlib.sha256).digest(),
            verifier=lambda payload, signature: hmac.compare_digest(
                signature, hmac.new(secret, payload, hashlib.sha256).digest()
            ),
            executor_instance_id=executor_instance_id,
            clock=clock,
        )


class Ed25519GrantAuthority(_SignedGrantAuthority):
    """Asymmetric production grant authority: only Broker holds the private key."""

    def __init__(
        self,
        *,
        executor_instance_id: str,
        public_key,
        private_key=None,
        clock=time.time,
    ) -> None:
        if public_key is None or not callable(getattr(public_key, "verify", None)):
            raise ValueError("Ed25519 public verifier is required.")
        if private_key is not None and not callable(getattr(private_key, "sign", None)):
            raise ValueError("Ed25519 private signer is invalid.")

        def verify(payload: bytes, signature: bytes) -> bool:
            try:
                public_key.verify(signature, payload)
                return True
            except Exception:
                return False

        super().__init__(
            signer=private_key.sign if private_key is not None else None,
            verifier=verify,
            executor_instance_id=executor_instance_id,
            clock=clock,
        )
