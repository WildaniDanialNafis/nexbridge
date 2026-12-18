from __future__ import annotations

import asyncio
import os
import socket
import stat
import subprocess
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .approval_protocol import ApprovalRequest, HMACGrantAuthority
from .unix_ipc import peer_credentials, receive_json, send_json

_MAX_OUTPUT_BYTES = 64 * 1024
_MAX_TIMEOUT_SECONDS = 120


def _request_from_payload(payload: dict[str, Any], granted_root: Path) -> ApprovalRequest:
    required = {"request_id", "project_path", "operation", "argv", "cwd"}
    if set(payload) != required:
        raise ValueError("Skema permintaan executor tidak valid.")
    project_path = Path(payload["project_path"])
    cwd = Path(payload["cwd"])
    return ApprovalRequest.create(
        request_id=payload["request_id"],
        project_path=project_path,
        granted_root=granted_root,
        operation=payload["operation"],
        argv=payload["argv"],
        working_directory=cwd,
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
        if not isinstance(request_payload, dict) or not isinstance(envelope["grant"], str):
            raise ValueError("Grant atau request executor tidak valid.")
        request = _request_from_payload(request_payload, self.granted_root)
        # consume() is atomic and rejects replay, expiry, tampering, and request mismatch.
        if not self.authority.consume(
            __import__("nexbridge_agent.approval_protocol", fromlist=["SignedApprovalGrant"]).SignedApprovalGrant(envelope["grant"]),
            request,
        ):
            raise PermissionError("Grant tidak valid, kedaluwarsa, atau sudah digunakan.")

        argv = request_payload["argv"]
        project = Path(request.project_path)
        if not isinstance(argv, list) or not argv:
            raise ValueError("Argumen executor tidak valid.")
        environment = {
            "PATH": os.defpath,
            "HOME": str(project),
            "LANG": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONNOUSERSITE": "1",
        }
        # Serialize launches while preserving one-time grant semantics.
        with self._lock:
            completed = subprocess.run(
                argv,
                cwd=project,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=self.timeout_seconds,
                check=False,
                close_fds=True,
                start_new_session=True,
            )
        output = completed.stdout[-_MAX_OUTPUT_BYTES:].decode("utf-8", errors="replace")
        return {
            "ok": completed.returncode == 0,
            "exit_code": completed.returncode,
            "output": output,
            "request_id": request.request_id,
            "project": project.name,
        }


class ExecutorUnixServer:
    """Small AF_UNIX server with private socket lifecycle and exact peer UID checks."""

    def __init__(
        self,
        *,
        socket_path: Path,
        handler: ExecutorRequestHandler,
        socket_mode: int = 0o600,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.handler = handler
        if socket_mode != 0o600:
            raise ValueError("Socket executor wajib bermode 0600.")
        self.socket_mode = socket_mode
        self._server: socket.socket | None = None
        self._stop = threading.Event()

    def bind(self) -> socket.socket:
        parent = self.socket_path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent_stat = parent.lstat()
        if not stat.S_ISDIR(parent_stat.st_mode) or parent.is_symlink():
            raise RuntimeError("Direktori socket harus direktori reguler, bukan symlink.")
        if parent_stat.st_uid != os.geteuid() or stat.S_IMODE(parent_stat.st_mode) & 0o077:
            raise PermissionError("Direktori socket harus dimiliki service executor dan privat.")
        if self.socket_path.exists() or self.socket_path.is_symlink():
            raise FileExistsError("Path socket sudah ada; tidak akan menghapus file/socket secara otomatis.")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(str(self.socket_path))
            os.chmod(self.socket_path, self.socket_mode, follow_symlinks=False)
            server.listen(16)
            server.settimeout(0.5)
        except Exception:
            server.close()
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
                    try:
                        result = self.handler.handle(connection)
                        send_json(connection, result)
                    except Exception as exc:
                        # Do not disclose command output, grant material, or filesystem details.
                        try:
                            send_json(connection, {"ok": False, "error": type(exc).__name__})
                        except (OSError, ValueError):
                            pass
        finally:
            server.close()
            self._server = None
            try:
                info = self.socket_path.lstat()
                if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                    self.socket_path.unlink()
            except FileNotFoundError:
                pass

    def stop(self) -> None:
        self._stop.set()


async def execute_via_broker_socket(
    *,
    socket_path: Path,
    broker_uid: int,
    request: ApprovalRequest,
    grant_token: str,
) -> dict[str, Any]:
    """Broker-side helper; callers must keep grant_token out of Agent responses/logs."""
    if not isinstance(grant_token, str) or not grant_token:
        raise ValueError("Grant broker tidak valid.")
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    try:
        raw_socket = writer.get_extra_info("socket")
        if raw_socket is None:
            raise ConnectionError("Socket executor tidak tersedia.")
        peer = peer_credentials(raw_socket)
        if peer.uid != broker_uid:
            raise PermissionError("Socket tujuan bukan executor milik UID yang diharapkan.")
        payload = {
            "request": {
                "request_id": request.request_id,
                "project_path": request.project_path,
                "operation": request.operation,
                "argv": [],
                "cwd": request.project_path,
            },
            "grant": grant_token,
        }
        # The caller must provide the exact argv via the request's digest-bound payload.
        # A digest alone cannot reconstruct argv; reject rather than send an incomplete request.
        raise NotImplementedError("Broker transport requires the original validated argv alongside ApprovalRequest.")
    finally:
        writer.close()
        await writer.wait_closed()
