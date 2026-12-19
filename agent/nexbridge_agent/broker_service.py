from __future__ import annotations

import asyncio
import re
import socket
import threading
from pathlib import Path
from typing import Any

from .approval_broker import ApprovalPrompt, OwnerApprovalBroker
from .approval_protocol import ApprovalRequest, HMACGrantAuthority
from .executor_process_service import forward_process_request
from .executor_service import execute_approved_request
from .unix_ipc import peer_credentials, receive_json, send_json

_SOCKET_NAME = re.compile(r"^@nexbridge-[A-Za-z0-9_.-]{1,90}$")
_PROCESS_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_REQUEST_FIELDS = {"request_id", "project", "operation", "argv", "operator_email"}
_PROCESS_MUTATIONS = {"package_script", "command_console", "bash_script"}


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
        executor_process_socket_name: str | None = None,
    ) -> None:
        if type(agent_uid) is not int or agent_uid < 0:
            raise ValueError("Agent UID tidak valid.")
        if type(executor_uid) is not int or executor_uid < 0:
            raise ValueError("Executor UID tidak valid.")
        self.socket_address = _abstract_address(socket_name)
        self.executor_socket_name = executor_socket_name
        _abstract_address(executor_socket_name)
        if executor_process_socket_name is not None:
            _abstract_address(executor_process_socket_name)
        self.executor_process_socket_name = executor_process_socket_name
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

    def _claim_request_id(self, request_id: Any) -> str:
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id):
            raise ValueError("Request ID broker tidak valid.")
        with self._seen_lock:
            if request_id in self._seen_request_ids:
                raise PermissionError("Request ID broker sudah pernah diproses.")
            if len(self._seen_request_ids) >= 10_000:
                raise RuntimeError("Kapasitas replay guard broker penuh; broker harus direstart.")
            self._seen_request_ids.add(request_id)
        return request_id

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
        return await execute_approved_request(
            socket_path=Path(self.executor_socket_name),
            executor_uid=self.executor_uid,
            request=request,
            argv=payload["argv"],
            grant=grant,
        )

    async def _process_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.executor_process_socket_name is None:
            raise RuntimeError("Executor process service belum dikonfigurasi.")
        action = payload.get("action")
        if action not in {"start", "read", "list", "stop"}:
            raise ValueError("Aksi process broker tidak dikenal.")
        if action == "list":
            if set(payload) != {"action", "request_id", "project"}:
                raise ValueError("Skema list process broker tidak valid.")
        elif action == "read":
            if set(payload) != {"action", "request_id", "project", "process_id", "after_sequence"}:
                raise ValueError("Skema read process broker tidak valid.")
            if not isinstance(payload["process_id"], str) or not _PROCESS_ID.fullmatch(payload["process_id"]):
                raise ValueError("Process ID tidak valid.")
            if type(payload["after_sequence"]) is not int or not 0 <= payload["after_sequence"] <= 2**63 - 1:
                raise ValueError("Output cursor tidak valid.")
        else:
            expected = {"action", "request_id", "project", "operation", "argv", "operator_email"}
            if action == "stop":
                expected.add("process_id")
                if not isinstance(payload.get("process_id"), str) or not _PROCESS_ID.fullmatch(payload["process_id"]):
                    raise ValueError("Process ID tidak valid.")
            if set(payload) != expected:
                raise ValueError("Skema mutasi process broker tidak valid.")
            if action == "start" and payload["operation"] not in _PROCESS_MUTATIONS:
                raise ValueError("Operasi start proses tidak diizinkan.")
            if action == "stop" and payload["operation"] != "stop_process":
                raise ValueError("Operasi stop proses tidak valid.")
            if not isinstance(payload["argv"], list) or not payload["argv"]:
                raise ValueError("Argumen proses tidak valid.")
            if payload["operator_email"] is not None and not isinstance(payload["operator_email"], str):
                raise ValueError("Metadata operator tidak valid.")

        project_name = payload.get("project")
        if not isinstance(project_name, str) or project_name not in self.broker.granted_projects:
            raise PermissionError("Proyek belum diberikan izin eksplisit kepada NexBridge.")
        project = self.granted_root / project_name
        if action == "list":
            envelope = {"action": "list", "project_path": str(project)}
        elif action == "read":
            envelope = {
                "action": "read",
                "project_path": str(project),
                "process_id": payload["process_id"],
                "after_sequence": payload["after_sequence"],
            }
        else:
            operation = payload["operation"]
            argv = payload["argv"]
            if action == "stop":
                expected_argv = ["nexbridge-process-stop", payload["process_id"]]
                if argv != expected_argv:
                    raise PermissionError("Argumen stop tidak cocok dengan process ID.")
            grant = await self.broker.approve(
                request_id=payload["request_id"],
                project_name=project_name,
                operation=operation,
                argv=argv,
                operator_email=payload["operator_email"],
            )
            request = ApprovalRequest.create(
                request_id=payload["request_id"],
                project_path=project,
                granted_root=self.granted_root,
                operation=operation,
                argv=argv,
                working_directory=project,
            )
            envelope = {
                "action": action,
                "request": {
                    "request_id": request.request_id,
                    "project_path": request.project_path,
                    "operation": request.operation,
                    "argv": argv,
                    "cwd": request.project_path,
                },
                "grant": grant.token,
            }
            if action == "stop":
                envelope["process_id"] = payload["process_id"]
        return await asyncio.to_thread(
            forward_process_request,
            socket_path=Path(self.executor_process_socket_name),
            executor_uid=self.executor_uid,
            envelope=envelope,
        )

    def _handle(self, connection: socket.socket) -> None:
        peer = peer_credentials(connection)
        if peer.uid != self.agent_uid:
            raise PermissionError("UID Agent tidak diizinkan.")
        payload = receive_json(connection)
        if not isinstance(payload, dict):
            raise ValueError("Permintaan broker harus berupa objek.")
        if payload.get("type") == "process":
            request_id = self._claim_request_id(payload.get("request_id"))
            process_payload = {key: value for key, value in payload.items() if key != "type"}
            process_payload["request_id"] = request_id
            result = asyncio.run(self._process_request(process_payload))
        else:
            if set(payload) != _REQUEST_FIELDS:
                raise ValueError("Skema permintaan broker tidak valid.")
            request_id = self._claim_request_id(payload["request_id"])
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
                    connection.settimeout(130)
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


def _request_sync(socket_name: str, broker_uid: int, payload: dict[str, Any]) -> dict[str, Any]:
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


async def request_process(
    *,
    socket_name: str,
    broker_uid: int,
    request_id: str,
    action: str,
    project: str,
    operation: str | None = None,
    argv: list[str] | None = None,
    process_id: str | None = None,
    after_sequence: int = 0,
    operator_email: str | None = None,
) -> dict[str, Any]:
    """Agent-facing process RPC; grant material remains inside Broker/Executor."""
    payload: dict[str, Any] = {
        "type": "process",
        "request_id": request_id,
        "action": action,
        "project": project,
    }
    if action in {"start", "stop"}:
        payload.update({
            "operation": operation,
            "argv": argv,
            "operator_email": operator_email,
        })
    if action in {"read", "stop"}:
        payload["process_id"] = process_id
    if action == "read":
        payload["after_sequence"] = after_sequence
    return await asyncio.to_thread(_request_sync, socket_name, broker_uid, payload)
