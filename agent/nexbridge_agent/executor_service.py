from __future__ import annotations

import asyncio
import os
import signal
import socket
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from .approval_protocol import ApprovalRequest, HMACGrantAuthority, SignedApprovalGrant
from .unix_ipc import peer_credentials, receive_json, send_json

_MAX_OUTPUT_BYTES = 48 * 1024
_MAX_TIMEOUT_SECONDS = 120


def _request_from_payload(payload: dict[str, Any], granted_root: Path) -> ApprovalRequest:
    required = {"request_id", "project_path", "operation", "argv", "cwd"}
    if set(payload) != required:
        raise ValueError("Skema permintaan executor tidak valid.")
    if not isinstance(payload["argv"], list):
        raise ValueError("Argumen executor tidak valid.")
    return ApprovalRequest.create(
        request_id=payload["request_id"],
        project_path=Path(payload["project_path"]),
        granted_root=granted_root,
        operation=payload["operation"],
        argv=payload["argv"],
        working_directory=Path(payload["cwd"]),
    )


class ExecutorRequestHandler:
    """Broker-only execution endpoint. The Agent must never connect to this socket."""

    def __init__(
        self,
        *,
        granted_root: Path,
        broker_uid: int,
        authority: HMACGrantAuthority,
        timeout_seconds: int = _MAX_TIMEOUT_SECONDS,
    ) -> None:
        if type(broker_uid) is not int or broker_uid < 0:
            raise ValueError("Broker UID tidak valid.")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= _MAX_TIMEOUT_SECONDS:
            raise ValueError("Batas waktu executor tidak valid.")
        self.granted_root = Path(granted_root)
        self.broker_uid = broker_uid
        self.authority = authority
        self.timeout_seconds = timeout_seconds
        self._lock = threading.Lock()

    def handle(self, connection: socket.socket) -> dict[str, Any]:
        peer = peer_credentials(connection)
        if peer.uid != self.broker_uid:
            raise PermissionError("Hanya owner broker yang boleh meminta eksekusi.")
        envelope = receive_json(connection)
        if set(envelope) != {"request", "grant"}:
            raise ValueError("Envelope executor tidak valid.")
        request_payload = envelope["request"]
        token = envelope["grant"]
        if not isinstance(request_payload, dict) or not isinstance(token, str):
            raise ValueError("Grant atau request executor tidak valid.")
        request = _request_from_payload(request_payload, self.granted_root)
        # consume() atomically rejects replay, expiry, tampering, and request mismatch.
        if not self.authority.consume(SignedApprovalGrant(token), request):
            raise PermissionError("Grant tidak valid, kedaluwarsa, atau sudah digunakan.")

        project = Path(request.project_path)
        argv = request_payload["argv"]
        environment = {
            "PATH": os.defpath,
            "HOME": str(project),
            "LANG": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONNOUSERSITE": "1",
        }
        with self._lock, tempfile.TemporaryFile() as output_file:
            process = subprocess.Popen(
                argv,
                cwd=project,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=output_file,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
            )
            try:
                exit_code = process.wait(timeout=self.timeout_seconds)
                timed_out = False
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                exit_code = process.wait()
            output_file.seek(0, os.SEEK_END)
            output_size = output_file.tell()
            output_file.seek(max(0, output_size - _MAX_OUTPUT_BYTES))
            output = output_file.read(_MAX_OUTPUT_BYTES).decode("utf-8", errors="replace")
            # Replacement characters can expand malformed byte streams. Keep the
            # UTF-8 response comfortably below the IPC frame limit.
            encoded_output = output.encode("utf-8")
            if len(encoded_output) > _MAX_OUTPUT_BYTES:
                output = encoded_output[-_MAX_OUTPUT_BYTES:].decode("utf-8", errors="ignore")
        return {
            "ok": not timed_out and exit_code == 0,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "output": output,
            "request_id": request.request_id,
            "project": project.name,
        }


class ExecutorUnixServer:
    """AF_UNIX server with private socket lifecycle and exact peer UID checks."""

    def __init__(
        self,
        *,
        socket_path: Path,
        handler: ExecutorRequestHandler,
        socket_mode: int = 0o600,
        socket_gid: int | None = None,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.handler = handler
        self._abstract = str(self.socket_path).startswith("@")
        if self._abstract and (socket_mode != 0o600 or socket_gid is not None):
            raise ValueError("Abstract socket tidak menerima mode file atau group.")
        if socket_mode not in {0o600, 0o660}:
            raise ValueError("Socket executor hanya boleh bermode 0600 atau 0660.")
        if socket_mode == 0o660 and (type(socket_gid) is not int or socket_gid < 0):
            raise ValueError("Socket 0660 wajib memiliki group broker yang eksplisit.")
        if socket_mode == 0o600 and socket_gid is not None:
            raise ValueError("Socket 0600 tidak menerima konfigurasi group.")
        self.socket_mode = socket_mode
        self.socket_gid = socket_gid
        self._server: socket.socket | None = None
        self._stop = threading.Event()

    def bind(self) -> socket.socket:
        if self._abstract:
            address = str(self.socket_path)[1:]
            if not address.startswith("nexbridge-") or len(address) > 100 or not address.replace("-", "").replace("_", "").replace(".", "").isalnum():
                raise ValueError("Nama abstract socket tidak valid.")
            bind_address = "\0" + address
        else:
            parent = self.socket_path.parent
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent_stat = parent.lstat()
            if not stat.S_ISDIR(parent_stat.st_mode) or parent.is_symlink():
                raise RuntimeError("Direktori socket harus direktori reguler, bukan symlink.")
            parent_mode = stat.S_IMODE(parent_stat.st_mode)
            if parent_stat.st_uid != os.geteuid() or parent_mode & 0o007:
                raise PermissionError("Direktori socket harus dimiliki executor dan tidak boleh world-accessible.")
            if self.socket_mode == 0o600 and parent_mode & 0o070:
                raise PermissionError("Direktori socket 0600 harus privat untuk executor.")
            if self.socket_mode == 0o660 and (
                parent_stat.st_gid != self.socket_gid
                or parent_mode & 0o050 != 0o050
                or parent_mode & 0o020
            ):
                raise PermissionError("Direktori socket 0660 harus dapat ditelusuri group broker tanpa group-write.")
            if self.socket_path.exists() or self.socket_path.is_symlink():
                raise FileExistsError("Path socket sudah ada; tidak akan menghapus file/socket secara otomatis.")
            bind_address = str(self.socket_path)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(bind_address)
            if not self._abstract and self.socket_gid is not None:
                os.chown(self.socket_path, -1, self.socket_gid, follow_symlinks=False)
            if not self._abstract:
                os.chmod(self.socket_path, self.socket_mode, follow_symlinks=False)
            server.listen(16)
            server.settimeout(0.5)
        except Exception:
            server.close()
            if not self._abstract:
                try:
                    info = self.socket_path.lstat()
                    if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                        self.socket_path.unlink()
                except FileNotFoundError:
                    pass
            raise
        self._server = server
        return server

    def serve_forever(self) -> None:
        server = self._server or self.bind()
        try:
            while not self._stop.is_set():
                try:
                    connection, _ = server.accept()
                except socket.timeout:
                    continue
                with connection:
                    connection.settimeout(5)
                    try:
                        result = self.handler.handle(connection)
                        send_json(connection, result)
                    except Exception as exc:
                        # Never disclose command output, grant material, or filesystem details.
                        try:
                            send_json(connection, {"ok": False, "error": type(exc).__name__})
                        except (OSError, ValueError):
                            pass
        finally:
            server.close()
            self._server = None
            if not self._abstract:
                try:
                    info = self.socket_path.lstat()
                    if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                        self.socket_path.unlink()
                except FileNotFoundError:
                    pass

    def stop(self) -> None:
        self._stop.set()


async def execute_approved_request(
    *,
    socket_path: Path,
    executor_uid: int,
    request: ApprovalRequest,
    argv: list[str],
    grant: SignedApprovalGrant,
) -> dict[str, Any]:
    """Broker-side transport. Never return or log the grant token to the Agent."""
    if not isinstance(grant, SignedApprovalGrant) or not grant.token:
        raise ValueError("Signed grant broker tidak valid.")
    return await asyncio.to_thread(
        _execute_approved_sync,
        socket_path,
        executor_uid,
        request,
        argv,
        grant,
    )


def _execute_approved_sync(
    socket_path: Path,
    executor_uid: int,
    request: ApprovalRequest,
    argv: list[str],
    grant: SignedApprovalGrant,
) -> dict[str, Any]:
    from .approval_protocol import command_digest
    if command_digest(argv, Path(request.project_path), operation=request.operation) != request.command_sha256:
        raise PermissionError("Argumen berubah setelah persetujuan owner.")
    request_payload = {
        "request_id": request.request_id,
        "project_path": request.project_path,
        "operation": request.operation,
        "argv": argv,
        "cwd": request.project_path,
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(130)
        address = str(socket_path)
        connection.connect("\0" + address[1:] if address.startswith("@") else address)
        peer = peer_credentials(connection)
        if peer.uid != executor_uid:
            raise PermissionError("Socket tujuan bukan executor dengan UID yang diharapkan.")
        send_json(connection, {"request": request_payload, "grant": grant.token})
        return receive_json(connection)
