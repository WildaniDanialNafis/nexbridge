from __future__ import annotations

import asyncio
import re
import socket
import stat
import threading
from pathlib import Path
from typing import Any

from .approval_broker import ApprovalPrompt, OwnerApprovalBroker
from .approval_protocol import ApprovalRequest, Ed25519GrantAuthority, HMACGrantAuthority, ONE_SHOT_OPERATIONS, canonical_project_path
from .executor_service import execute_approved_request, execute_process_rpc
from .unix_ipc import peer_credentials, receive_json, send_json

_SOCKET_NAME = re.compile(r"^@nexbridge-[A-Za-z0-9_.-]{1,90}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_PROCESS_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
_MAX_CURSOR = 2**63 - 1
_REQUEST_FIELDS = {"request_id", "project", "operation", "argv", "operator_email"}


def _abstract_address(name: str) -> str:
    if not isinstance(name, str) or not _SOCKET_NAME.fullmatch(name):
        raise ValueError("Nama abstract socket NexBridge tidak valid.")
    return "\0" + name[1:]


def _executor_socket_name(name: str) -> str:
    if isinstance(name, str) and _SOCKET_NAME.fullmatch(name):
        return name
    path = Path(name) if isinstance(name, str) else Path()
    if path != Path("/run/nexbridge/executor.sock"):
        raise ValueError("Executor socket must use /run/nexbridge/executor.sock.")
    if path.parent.is_symlink() or not path.parent.is_absolute():
        raise PermissionError("Executor runtime socket directory must not be a symlink.")
    return str(path)


def validate_executor_socket_metadata(
    parent_info: object,
    socket_info: object,
    *,
    expected_uid: int,
    expected_gid: int,
) -> None:
    if (
        not stat.S_ISDIR(parent_info.st_mode)
        or parent_info.st_uid != expected_uid
        or parent_info.st_gid != expected_gid
        or stat.S_IMODE(parent_info.st_mode) != 0o750
        or not stat.S_ISSOCK(socket_info.st_mode)
        or socket_info.st_uid != expected_uid
        or socket_info.st_gid != expected_gid
        or stat.S_IMODE(socket_info.st_mode) != 0o660
        or socket_info.st_nlink != 1
    ):
        raise PermissionError("Executor runtime socket owner, group, type, or mode is unsafe.")


def request_executor_instance_id(
    socket_name: str,
    *,
    executor_uid: int,
    executor_gid: int | None = None,
) -> str:
    """Authenticate the Executor peer and retrieve its fresh per-start instance ID."""
    if type(executor_uid) is not int or executor_uid <= 0:
        raise ValueError("Executor UID is invalid.")
    if socket_name.startswith("@"):
        address = _abstract_address(socket_name)
    else:
        if type(executor_gid) is not int or executor_gid <= 0:
            raise ValueError("Executor shared GID is required for filesystem socket authentication.")
        path = Path(_executor_socket_name(socket_name))
        try:
            parent_info = path.parent.lstat()
            socket_info = path.lstat()
        except OSError as exc:
            raise PermissionError("Executor runtime socket is unavailable.") from exc
        validate_executor_socket_metadata(
            parent_info,
            socket_info,
            expected_uid=executor_uid,
            expected_gid=executor_gid,
        )
        address = str(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5.0)
        connection.connect(address)
        peer = peer_credentials(connection)
        if peer.uid != executor_uid:
            raise PermissionError("Executor handshake peer UID does not match the configured Executor.")
        send_json(connection, {"hello": True})
        response = receive_json(connection)
    if (
        not isinstance(response, dict)
        or set(response) != {"ok", "executor_instance_id"}
        or response["ok"] is not True
        or not isinstance(response["executor_instance_id"], str)
        or not re.fullmatch(r"[A-Fa-f0-9]{64}", response["executor_instance_id"])
    ):
        raise PermissionError("Executor returned an invalid instance identity handshake.")
    return response["executor_instance_id"]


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
        authority: HMACGrantAuthority | Ed25519GrantAuthority,
    ) -> None:
        if type(agent_uid) is not int or agent_uid < 0:
            raise ValueError("Agent UID tidak valid.")
        if type(executor_uid) is not int or executor_uid < 0:
            raise ValueError("Executor UID tidak valid.")
        self.socket_address = _abstract_address(socket_name)
        self.executor_socket_name = _executor_socket_name(executor_socket_name)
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

    def _validate_project(self, project_name: str) -> Path:
        if (
            not isinstance(project_name, str)
            or not _PROJECT_NAME.fullmatch(project_name)
            or project_name in {".", ".."}
            or "/" in project_name
            or "\\" in project_name
            or "\x00" in project_name
        ):
            raise ValueError("Nama proyek broker tidak valid.")
        if project_name not in self.broker.granted_projects:
            raise PermissionError("Proyek belum diberikan izin eksplisit kepada NexBridge.")
        return canonical_project_path(self.granted_root / project_name, self.granted_root)

    @staticmethod
    def _validate_request_id(request_id: str) -> None:
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID broker tidak valid.")

    def _claim_request_id(self, request_id: str) -> None:
        self._validate_request_id(request_id)
        with self._seen_lock:
            if request_id in self._seen_request_ids:
                raise PermissionError("Request ID broker sudah pernah diproses.")
            if len(self._seen_request_ids) >= 10_000:
                raise RuntimeError("Kapasitas replay guard broker penuh; broker harus direstart.")
            self._seen_request_ids.add(request_id)

    async def _approve_and_execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        grant = await self.broker.approve(
            request_id=payload["request_id"],
            project_name=payload["project"],
            operation=payload["operation"],
            argv=payload["argv"],
            operator_email=payload["operator_email"],
        )
        project = self._validate_project(payload["project"])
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

    async def _process_rpc(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = payload.get("action")
        if action not in {"start", "read", "list", "stop"}:
            raise ValueError("Broker process RPC action tidak dikenal.")

        if action == "start":
            required = {"action", "request_id", "project", "argv", "operator_email"}
            if set(payload) != required:
                raise ValueError("Skema broker process start tidak valid.")
            if not isinstance(payload["argv"], list) or not payload["argv"]:
                raise ValueError("Argumen process start tidak valid.")
            if payload["operator_email"] is not None and not isinstance(payload["operator_email"], str):
                raise ValueError("Metadata operator tidak valid.")
            project = self._validate_project(payload["project"])
            ApprovalRequest.create(
                request_id=payload["request_id"],
                project_path=project,
                granted_root=self.granted_root,
                operation="package_script",
                argv=payload["argv"],
                working_directory=project,
            )
            self._claim_request_id(payload["request_id"])
            grant = await self.broker.approve(
                request_id=payload["request_id"],
                project_name=payload["project"],
                operation="package_script",
                argv=payload["argv"],
                operator_email=payload["operator_email"],
            )
            request = ApprovalRequest.create(
                request_id=payload["request_id"],
                project_path=project,
                granted_root=self.granted_root,
                operation="package_script",
                argv=payload["argv"],
                working_directory=project,
            )
            rpc = {
                "action": "start",
                "request_id": request.request_id,
                "project_path": request.project_path,
                "operation": request.operation,
                "argv": payload["argv"],
                "cwd": request.project_path,
            }
            return await execute_process_rpc(
                socket_path=Path(self.executor_socket_name),
                executor_uid=self.executor_uid,
                rpc=rpc,
                grant=grant,
            )

        if action == "stop":
            required = {"action", "request_id", "project", "process_id", "operator_email"}
            if set(payload) != required:
                raise ValueError("Skema broker process stop tidak valid.")
            process_id = payload["process_id"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Process ID broker tidak valid.")
            if payload["operator_email"] is not None and not isinstance(payload["operator_email"], str):
                raise ValueError("Metadata operator tidak valid.")
            project = self._validate_project(payload["project"])
            argv = ["nexbridge-process-stop", process_id]
            ApprovalRequest.create(
                request_id=payload["request_id"],
                project_path=project,
                granted_root=self.granted_root,
                operation="stop_process",
                argv=argv,
                working_directory=project,
            )
            self._claim_request_id(payload["request_id"])
            grant = await self.broker.approve(
                request_id=payload["request_id"],
                project_name=payload["project"],
                operation="stop_process",
                argv=argv,
                operator_email=payload["operator_email"],
            )
            request = ApprovalRequest.create(
                request_id=payload["request_id"],
                project_path=project,
                granted_root=self.granted_root,
                operation="stop_process",
                argv=argv,
                working_directory=project,
            )
            rpc = {
                "action": "stop",
                "request_id": request.request_id,
                "project_path": request.project_path,
                "operation": request.operation,
                "process_id": process_id,
                "argv": argv,
                "cwd": request.project_path,
            }
            return await execute_process_rpc(
                socket_path=Path(self.executor_socket_name),
                executor_uid=self.executor_uid,
                rpc=rpc,
                grant=grant,
            )

        if action == "read":
            required = {"action", "request_id", "project", "process_id", "after_sequence"}
            if set(payload) != required:
                raise ValueError("Skema broker process read tidak valid.")
            if not isinstance(payload["process_id"], str) or not _PROCESS_ID.fullmatch(payload["process_id"]):
                raise ValueError("Process ID broker tidak valid.")
            cursor = payload["after_sequence"]
            if type(cursor) is not int or not 0 <= cursor <= _MAX_CURSOR:
                raise ValueError("Cursor process read tidak valid.")
            self._validate_request_id(payload["request_id"])
            project = self._validate_project(payload["project"])
            rpc = {
                "action": "read",
                "request_id": payload["request_id"],
                "project_path": str(project),
                "process_id": payload["process_id"],
                "after_sequence": cursor,
            }
            return await execute_process_rpc(
                socket_path=Path(self.executor_socket_name),
                executor_uid=self.executor_uid,
                rpc=rpc,
            )

        required = {"action", "request_id", "project"}
        if set(payload) != required:
            raise ValueError("Skema broker process list tidak valid.")
        self._validate_request_id(payload["request_id"])
        project = self._validate_project(payload["project"])
        rpc = {
            "action": "list",
            "request_id": payload["request_id"],
            "project_path": str(project),
        }
        return await execute_process_rpc(
            socket_path=Path(self.executor_socket_name),
            executor_uid=self.executor_uid,
            rpc=rpc,
        )

    def _handle(self, connection: socket.socket) -> None:
        peer = peer_credentials(connection)
        if peer.uid != self.agent_uid:
            raise PermissionError("UID Agent tidak diizinkan.")
        payload = receive_json(connection)
        if "action" in payload:
            result = asyncio.run(self._process_rpc(payload))
            send_json(connection, result)
            return
        if set(payload) != _REQUEST_FIELDS:
            raise ValueError("Skema permintaan broker tidak valid.")
        request_id = payload["request_id"]
        if not isinstance(payload["project"], str) or not isinstance(payload["operation"], str):
            raise ValueError("Proyek atau operasi tidak valid.")
        if payload["operation"] not in ONE_SHOT_OPERATIONS:
            raise PermissionError("Operasi ini wajib memakai RPC process lifecycle khusus.")
        if not isinstance(payload["argv"], list) or not payload["argv"]:
            raise ValueError("Argumen eksekusi tidak valid.")
        if payload["operator_email"] is not None and not isinstance(payload["operator_email"], str):
            raise ValueError("Metadata operator tidak valid.")
        project_path = self._validate_project(payload["project"])
        ApprovalRequest.create(
            request_id=request_id,
            project_path=project_path,
            granted_root=self.granted_root,
            operation=payload["operation"],
            argv=payload["argv"],
            working_directory=project_path,
        )
        self._claim_request_id(request_id)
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


def _request_sync(
    socket_name: str,
    broker_uid: int,
    payload: dict[str, Any],
    *,
    timeout_seconds: int = 130,
) -> dict[str, Any]:
    if type(broker_uid) is not int or broker_uid < 0:
        raise ValueError("Broker UID tidak valid.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout_seconds)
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
    if operation not in ONE_SHOT_OPERATIONS:
        raise ValueError("Operation requires the dedicated process lifecycle RPC.")
    payload = {
        "request_id": request_id,
        "project": project,
        "operation": operation,
        "argv": argv,
        "operator_email": operator_email,
    }
    return await asyncio.to_thread(_request_sync, socket_name, broker_uid, payload)


async def request_process_rpc(
    *,
    socket_name: str,
    broker_uid: int,
    action: str,
    request_id: str,
    project: str,
    argv: list[str] | None = None,
    process_id: str | None = None,
    after_sequence: int | None = None,
    operator_email: str | None = None,
) -> dict[str, Any]:
    """Agent-facing process client. It cannot supply or receive signed grants."""
    if action == "start":
        payload = {
            "action": action,
            "request_id": request_id,
            "project": project,
            "argv": argv,
            "operator_email": operator_email,
        }
    elif action == "stop":
        payload = {
            "action": action,
            "request_id": request_id,
            "project": project,
            "process_id": process_id,
            "operator_email": operator_email,
        }
    elif action == "read":
        payload = {
            "action": action,
            "request_id": request_id,
            "project": project,
            "process_id": process_id,
            "after_sequence": after_sequence,
        }
    elif action == "list":
        payload = {"action": action, "request_id": request_id, "project": project}
    else:
        raise ValueError("Process RPC action tidak dikenal.")
    return await asyncio.to_thread(
        _request_sync,
        socket_name,
        broker_uid,
        payload,
        timeout_seconds=130 if action in {"start", "stop"} else 10,
    )
