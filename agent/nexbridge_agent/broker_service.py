from __future__ import annotations

import asyncio
import re
import socket
import threading
from pathlib import Path
from typing import Any

from .approval_broker import ApprovalPrompt, OwnerApprovalBroker
from .approval_protocol import ApprovalRequest, HMACGrantAuthority
from .executor_service import execute_approved_request
from .unix_ipc import peer_credentials, receive_json, send_json

_SOCKET_NAME = re.compile(r"^@nexbridge-[A-Za-z0-9_.-]{1,90}$")
_REQUEST_FIELDS = {"request_id", "project", "operation", "argv", "operator_email"}


def _abstract_address(name: str) -> str:
    if not isinstance(name, str) or not _SOCKET_NAME.fullmatch(name):
        raise ValueError("Nama abstract socket NexBridge tidak valid.")
    return "\0" + name[1:]


class OwnerBrokerServer:
    """Interactive owner-session broker; signed grants never cross to the Agent."""

    def __init__(
        self,
        *,
        socket_name: str,
        agent_uid: int,
        executor_socket_name: str,
        executor_uid: int,
        granted_root: Path,
        granted_projects: set[str],
        prompt: ApprovalPrompt,
        authority: HMACGrantAuthority,
    ) -> None:
        if type(agent_uid) is not int or agent_uid < 0:
            raise ValueError("Agent UID tidak valid.")
        if type(executor_uid) is not int or executor_uid < 0:
            raise ValueError("Executor UID tidak valid.")
        self.socket_address = _abstract_address(socket_name)
        self.executor_socket_name = executor_socket_name
        _abstract_address(executor_socket_name)
        self.agent_uid = agent_uid
        self.executor_uid = executor_uid
        self.granted_root = Path(granted_root)
        self.authority = authority
        self.broker = OwnerApprovalBroker(
            granted_root=self.granted_root,
            granted_projects=granted_projects,
            prompt=prompt,
            authority=authority,
        )
        self._server: socket.socket | None = None
        self._stop = threading.Event()
        self._seen_request_ids: set[str] = set()
        self._seen_lock = threading.Lock()

    async def _approve_and_execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        grant = await self.broker.approve(
            request_id=payload["request_id"],
            project_name=payload["project"],
            operation=payload["operation"],
            argv=payload["argv"],
            operator_email=payload["operator_email"],
        )
        project = self.granted_root / payload["project"]
        request = ApprovalRequest.create(
            request_id=payload["request_id"],
            project_path=project,
            granted_root=self.granted_root,
            operation=payload["operation"],
            argv=payload["argv"],
            working_directory=project,
        )
        # Grant is forwarded directly to executor and is never returned to the caller.
        return await execute_approved_request(
            socket_path=Path(self.executor_socket_name),
            executor_uid=self.executor_uid,
            request=request,
            argv=payload["argv"],
            grant=grant,
        )

    def _handle(self, connection: socket.socket) -> None:
        peer = peer_credentials(connection)
        if peer.uid != self.agent_uid:
            raise PermissionError("UID Agent tidak diizinkan.")
        payload = receive_json(connection)
        if set(payload) != _REQUEST_FIELDS:
            raise ValueError("Skema permintaan broker tidak valid.")
        request_id = payload["request_id"]
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id):
            raise ValueError("Request ID broker tidak valid.")
        if not isinstance(payload["project"], str) or not isinstance(payload["operation"], str):
            raise ValueError("Proyek atau operasi tidak valid.")
        if not isinstance(payload["argv"], list) or not payload["argv"]:
            raise ValueError("Argumen eksekusi tidak valid.")
        if payload["operator_email"] is not None and not isinstance(payload["operator_email"], str):
            raise ValueError("Metadata operator tidak valid.")
        project_path = self.granted_root / payload["project"]
        ApprovalRequest.create(
            request_id=request_id,
            project_path=project_path,
            granted_root=self.granted_root,
            operation=payload["operation"],
            argv=payload["argv"],
            working_directory=project_path,
        )
        with self._seen_lock:
            if request_id in self._seen_request_ids:
                raise PermissionError("Request ID broker sudah pernah diproses.")
            if len(self._seen_request_ids) >= 10_000:
                raise RuntimeError("Kapasitas replay guard broker penuh; broker harus direstart.")
            self._seen_request_ids.add(request_id)
        result = asyncio.run(self._approve_and_execute(payload))
        send_json(connection, result)

    def bind(self) -> socket.socket:
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(self.socket_address)
        server.listen(8)
        server.settimeout(0.5)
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
                        self._handle(connection)
                    except Exception as exc:
                        try:
                            send_json(connection, {"ok": False, "error": type(exc).__name__})
                        except (OSError, ValueError):
                            pass
        finally:
            server.close()
            self._server = None

    def stop(self) -> None:
        self._stop.set()


def _request_sync(
    socket_name: str,
    broker_uid: int,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if type(broker_uid) is not int or broker_uid < 0:
        raise ValueError("Broker UID tidak valid.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(130)
        connection.connect(_abstract_address(socket_name))
        peer = peer_credentials(connection)
        if peer.uid != broker_uid:
            raise PermissionError("Socket tujuan bukan owner broker yang diharapkan.")
        send_json(connection, payload)
        return receive_json(connection)


async def request_execution(
    *,
    socket_name: str,
    broker_uid: int,
    request_id: str,
    project: str,
    operation: str,
    argv: list[str],
    operator_email: str | None = None,
) -> dict[str, Any]:
    """Agent client. It receives execution results only, never an approval grant."""
    payload = {
        "request_id": request_id,
        "project": project,
        "operation": operation,
        "argv": argv,
        "operator_email": operator_email,
    }
    return await asyncio.to_thread(_request_sync, socket_name, broker_uid, payload)
