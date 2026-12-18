from __future__ import annotations

import re
import socket
from pathlib import Path
from typing import Any

from .approval_protocol import ApprovalRequest, HMACGrantAuthority, SignedApprovalGrant
from .executor_process_control import ExecutorProcessController
from .unix_ipc import peer_credentials, receive_json, send_json

_PROCESS_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_REQUEST_FIELDS = {"request_id", "project_path", "operation", "argv", "cwd"}


class ExecutorProcessRequestHandler:
    """Broker-only IPC handler for the Executor-owned persistent process table.

    The Agent must never connect to this handler. Mutating operations consume
    one short-lived grant bound to the exact request; read/list remain scoped
    to a canonical project and are still restricted to the Broker UID.
    """

    def __init__(
        self,
        *,
        granted_root: Path,
        broker_uid: int,
        authority: HMACGrantAuthority,
        controller: ExecutorProcessController | None = None,
    ) -> None:
        if type(broker_uid) is not int or broker_uid < 0:
            raise ValueError("Broker UID tidak valid.")
        self.granted_root = Path(granted_root).resolve(strict=True)
        self.broker_uid = broker_uid
        self.authority = authority
        self.controller = controller or ExecutorProcessController(
            granted_root=self.granted_root
        )

    def _request(self, payload: Any) -> ApprovalRequest:
        if not isinstance(payload, dict) or set(payload) != _REQUEST_FIELDS:
            raise ValueError("Skema approval proses tidak valid.")
        if not isinstance(payload["argv"], list):
            raise ValueError("Argumen proses tidak valid.")
        return ApprovalRequest.create(
            request_id=payload["request_id"],
            project_path=Path(payload["project_path"]),
            granted_root=self.granted_root,
            operation=payload["operation"],
            argv=payload["argv"],
            working_directory=Path(payload["cwd"]),
        )

    def _consume(self, request_payload: Any, token: Any) -> ApprovalRequest:
        if not isinstance(token, str) or not token:
            raise PermissionError("Grant proses wajib disertakan.")
        request = self._request(request_payload)
        if not self.authority.consume(SignedApprovalGrant(token), request):
            raise PermissionError("Grant tidak valid, kedaluwarsa, atau sudah digunakan.")
        return request

    def handle(self, connection: socket.socket) -> dict[str, Any]:
        peer = peer_credentials(connection)
        if peer.uid != self.broker_uid:
            raise PermissionError("Hanya Broker yang boleh mengakses process controller.")
        envelope = receive_json(connection)
        if not isinstance(envelope, dict):
            raise ValueError("Envelope proses tidak valid.")
        action = envelope.get("action")
        if action == "start":
            if set(envelope) != {"action", "request", "grant"}:
                raise ValueError("Skema start proses tidak valid.")
            request = self._consume(envelope["request"], envelope["grant"])
            payload = envelope["request"]
            result = self.controller.start(
                project_path=payload["project_path"],
                argv=payload["argv"],
                request=request,
            )
            return {"ok": True, **result}
        if action == "stop":
            if set(envelope) != {"action", "request", "grant", "process_id"}:
                raise ValueError("Skema stop proses tidak valid.")
            process_id = envelope["process_id"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Process ID tidak valid.")
            request = self._consume(envelope["request"], envelope["grant"])
            result = self.controller.stop(
                project_path=envelope["request"]["project_path"],
                process_id=process_id,
                request=request,
            )
            return {"ok": True, **result}
        if action == "read":
            if set(envelope) != {"action", "project_path", "process_id", "after_sequence"}:
                raise ValueError("Skema read proses tidak valid.")
            return {
                "ok": True,
                **self.controller.read(
                    project_path=envelope["project_path"],
                    process_id=envelope["process_id"],
                    after_sequence=envelope["after_sequence"],
                ),
            }
        if action == "list":
            if set(envelope) != {"action", "project_path"}:
                raise ValueError("Skema list proses tidak valid.")
            return {
                "ok": True,
                "processes": self.controller.list(project_path=envelope["project_path"]),
            }
        raise ValueError("Aksi process controller tidak dikenal.")

    def serve_connection(self, connection: socket.socket) -> None:
        try:
            send_json(connection, self.handle(connection))
        except Exception as exc:
            send_json(connection, {"ok": False, "error": type(exc).__name__})

    def shutdown(self) -> None:
        self.controller.shutdown()


def forward_process_request(
    *,
    socket_path: Path,
    executor_uid: int,
    envelope: dict[str, Any],
) -> dict[str, Any]:
    """Broker-side transport to the dedicated Executor process socket."""
    if type(executor_uid) is not int or executor_uid < 0:
        raise ValueError("Executor UID tidak valid.")
    if not isinstance(envelope, dict):
        raise ValueError("Envelope process IPC tidak valid.")
    address = str(socket_path)
    if address.startswith("@"):
        address = "\\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(10)
        connection.connect(address)
        peer = peer_credentials(connection)
        if peer.uid != executor_uid:
            raise PermissionError("Socket tujuan bukan Executor dengan UID yang diharapkan.")
        send_json(connection, envelope)
        return receive_json(connection)
