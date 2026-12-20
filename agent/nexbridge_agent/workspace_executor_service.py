from __future__ import annotations

import re
import socket
from typing import Any

from .approval_protocol import Ed25519GrantVerifier, SignedApprovalGrant, WorkspaceApprovalRequest
from .project_store_client import BoundWorkspace
from .workspace_package_controller import WorkspacePackageScriptController
from .unix_ipc import peer_credentials, receive_json

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


class WorkspaceExecutorRequestHandler:
    """Path-free Broker RPC handler for workspace-bound package-script starts.

    This handler deliberately exposes no project_path/cwd compatibility path.
    Process read/list/stop are not enabled here until their workspace-bound
    authorization contract is implemented; callers must not fall back to the
    legacy ExecutorRequestHandler for this endpoint.
    """

    _RPC_FIELDS = {
        "action",
        "request_id",
        "operation",
        "argv",
        "workspace_id",
        "project_id",
        "snapshot_id",
        "snapshot_digest",
        "source_generation",
        "executor_uid",
        "package_manifest_sha256",
    }

    def __init__(
        self,
        *,
        broker_uid: int,
        executor_uid: int,
        authority: Ed25519GrantVerifier,
        package_controller: WorkspacePackageScriptController,
    ) -> None:
        if type(broker_uid) is not int or broker_uid <= 0:
            raise ValueError("Broker UID must be a non-root integer.")
        if type(executor_uid) is not int or executor_uid <= 0 or executor_uid != package_controller.executor_uid:
            raise ValueError("Workspace package controller must use the configured Executor UID.")
        if not isinstance(authority, Ed25519GrantVerifier):
            raise ValueError("Executor Ed25519 grant verifier is required.")
        if package_controller.authority is not authority:
            raise ValueError("Workspace handler and package controller must share the grant verifier.")
        self.broker_uid = broker_uid
        self.executor_uid = executor_uid
        self.authority = authority
        self.package_controller = package_controller

    @staticmethod
    def _parse_workspace_request(rpc: dict[str, Any]) -> tuple[BoundWorkspace, WorkspaceApprovalRequest, list[str]]:
        if set(rpc) != WorkspaceExecutorRequestHandler._RPC_FIELDS:
            raise ValueError("Path-free workspace process-start schema is invalid.")
        if rpc["action"] != "start" or rpc["operation"] != "package_script":
            raise PermissionError("Only workspace-bound package-script start is enabled.")
        if not isinstance(rpc["request_id"], str) or not _REQUEST_ID.fullmatch(rpc["request_id"]):
            raise ValueError("Workspace request ID is invalid.")
        if not isinstance(rpc["argv"], list) or len(rpc["argv"]) != 3 or any(not isinstance(v, str) for v in rpc["argv"]):
            raise ValueError("Workspace package-script argv is invalid.")
        for field in ("workspace_id", "snapshot_id"):
            if not isinstance(rpc[field], str) or not _OPAQUE_ID.fullmatch(rpc[field]):
                raise ValueError(f"{field} is invalid.")
        for field in ("snapshot_digest", "source_generation", "package_manifest_sha256"):
            if not isinstance(rpc[field], str) or not _SHA256.fullmatch(rpc[field]):
                raise ValueError(f"{field} is invalid.")
        if not isinstance(rpc["project_id"], str) or not rpc["project_id"] or len(rpc["project_id"]) > 128:
            raise ValueError("Project ID is invalid.")
        if type(rpc["executor_uid"]) is not int or rpc["executor_uid"] <= 0:
            raise ValueError("Workspace Executor UID is invalid.")

        workspace = BoundWorkspace(
            workspace_id=rpc["workspace_id"],
            project_id=rpc["project_id"],
            snapshot_id=rpc["snapshot_id"],
            digest=rpc["snapshot_digest"],
            source_generation=rpc["source_generation"],
            executor_uid=rpc["executor_uid"],
        )
        request = WorkspaceApprovalRequest(
            request_id=rpc["request_id"],
            operation="package_script",
            command_sha256=WorkspaceExecutorRequestHandler._command_digest(
                rpc["argv"], rpc["package_manifest_sha256"]
            ),
            project_id=rpc["project_id"],
            snapshot_id=rpc["snapshot_id"],
            snapshot_digest=rpc["snapshot_digest"],
            source_generation=rpc["source_generation"],
            workspace_id=rpc["workspace_id"],
        )
        return workspace, request, rpc["argv"]

    @staticmethod
    def _command_digest(argv: list[str], package_manifest_sha256: str) -> str:
        import hashlib
        import json

        return hashlib.sha256(json.dumps(
            {
                "argv": argv,
                "operation": "package_script",
                "package_manifest_sha256": package_manifest_sha256,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")).hexdigest()

    def handle(self, connection: socket.socket) -> dict[str, object]:
        peer = peer_credentials(connection)
        if peer.uid != self.broker_uid:
            raise PermissionError("Only the configured owner Broker UID may request workspace execution.")
        envelope = receive_json(connection)
        if not isinstance(envelope, dict) or set(envelope) != {"rpc", "grant"}:
            raise ValueError("Workspace Executor envelope must contain exactly rpc and grant.")
        rpc = envelope["rpc"]
        token = envelope["grant"]
        if not isinstance(rpc, dict) or not isinstance(token, str) or not token:
            raise ValueError("Workspace Executor grant envelope is invalid.")
        workspace, request, argv = self._parse_workspace_request(rpc)
        if workspace.executor_uid != self.executor_uid:
            raise PermissionError("Workspace is not bound to this Executor identity.")
        return self.package_controller.start(
            workspace=workspace,
            request=request,
            grant=SignedApprovalGrant(token),
            argv=argv,
        )

    def shutdown(self) -> None:
        self.package_controller.shutdown()
