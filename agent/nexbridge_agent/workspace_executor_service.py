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
_PROCESS_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class WorkspaceExecutorRequestHandler:
    """Path-free Broker RPC handler for workspace-bound process lifecycle.

    This endpoint accepts only opaque workspace identities; it never accepts
    project_path/cwd compatibility fields. Start and stop require one-time
    signed grants, while read/list are bound to the authenticated Project Store
    workspace record by the package controller.
    """

    _WORKSPACE_FIELDS = {
        "action", "request_id", "workspace_id", "project_id", "snapshot_id",
        "snapshot_digest", "source_generation", "executor_uid",
    }
    _START_FIELDS = _WORKSPACE_FIELDS | {"operation", "argv", "package_manifest_sha256"}
    _READ_FIELDS = _WORKSPACE_FIELDS | {"process_id", "after_sequence"}
    _LIST_FIELDS = _WORKSPACE_FIELDS
    _STOP_FIELDS = _WORKSPACE_FIELDS | {"operation", "process_id"}
    _GIT_STATUS_FIELDS = _WORKSPACE_FIELDS | {"process_id"}
    _GIT_MUTATION_FIELDS = _WORKSPACE_FIELDS | {"operation", "process_id", "argv"}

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
    def _parse_workspace_identity(rpc: dict[str, Any], expected_fields: set[str]) -> tuple[BoundWorkspace, str]:
        if set(rpc) != expected_fields:
            raise ValueError("Path-free workspace process RPC schema is invalid.")
        if not isinstance(rpc["request_id"], str) or not _REQUEST_ID.fullmatch(rpc["request_id"]):
            raise ValueError("Workspace request ID is invalid.")
        for field in ("workspace_id", "snapshot_id"):
            if not isinstance(rpc[field], str) or not _OPAQUE_ID.fullmatch(rpc[field]):
                raise ValueError(f"{field} is invalid.")
        for field in ("snapshot_digest", "source_generation"):
            if not isinstance(rpc[field], str) or not _SHA256.fullmatch(rpc[field]):
                raise ValueError(f"{field} is invalid.")
        if not isinstance(rpc["project_id"], str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", rpc["project_id"]):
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
        return workspace, rpc["request_id"]

    @staticmethod
    def _parse_workspace_request(rpc: dict[str, Any]) -> tuple[BoundWorkspace, WorkspaceApprovalRequest, list[str]]:
        workspace, request_id = WorkspaceExecutorRequestHandler._parse_workspace_identity(
            rpc, WorkspaceExecutorRequestHandler._START_FIELDS
        )
        if rpc["action"] != "start" or rpc["operation"] != "package_script":
            raise PermissionError("Only workspace-bound package-script start is enabled.")
        if not isinstance(rpc["argv"], list) or len(rpc["argv"]) != 3 or any(not isinstance(v, str) for v in rpc["argv"]):
            raise ValueError("Workspace package-script argv is invalid.")
        if not isinstance(rpc["package_manifest_sha256"], str) or not _SHA256.fullmatch(rpc["package_manifest_sha256"]):
            raise ValueError("Workspace package manifest digest is invalid.")
        request = WorkspaceApprovalRequest.create(
            request_id=request_id,
            argv=rpc["argv"],
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            snapshot_digest=workspace.digest,
            source_generation=workspace.source_generation,
            workspace_id=workspace.workspace_id,
            package_manifest_sha256=rpc["package_manifest_sha256"],
        )
        return workspace, request, rpc["argv"]

    def handle(self, connection: socket.socket) -> dict[str, object]:
        peer = peer_credentials(connection)
        if peer.uid != self.broker_uid:
            raise PermissionError("Only the configured owner Broker UID may request workspace execution.")
        envelope = receive_json(connection)
        if not isinstance(envelope, dict) or set(envelope) not in ({"rpc"}, {"rpc", "grant"}):
            raise ValueError("Workspace Executor envelope must contain rpc and only an action-appropriate grant.")
        rpc = envelope["rpc"]
        token = envelope.get("grant")
        if not isinstance(rpc, dict) or ("grant" in envelope and (not isinstance(token, str) or not token)):
            raise ValueError("Workspace Executor envelope is invalid.")
        action = rpc.get("action")
        if action == "start":
            if set(envelope) != {"rpc", "grant"} or not isinstance(token, str) or not token:
                raise ValueError("Workspace start requires exactly one signed grant.")
            workspace, request, argv = self._parse_workspace_request(rpc)
            if workspace.executor_uid != self.executor_uid:
                raise PermissionError("Workspace is not bound to this Executor identity.")
            result = self.package_controller.start(
                workspace=workspace, request=request, grant=SignedApprovalGrant(token), argv=argv,
            )
            return {"ok": True, "action": action, **result}

        if action in {"read", "list"}:
            if set(envelope) != {"rpc"}:
                raise ValueError("Workspace read/list does not accept a grant.")
            fields = self._READ_FIELDS if action == "read" else self._LIST_FIELDS
            workspace, _request_id = self._parse_workspace_identity(rpc, fields)
            if workspace.executor_uid != self.executor_uid:
                raise PermissionError("Workspace is not bound to this Executor identity.")
            if action == "list":
                processes = self.package_controller.list_processes(workspace=workspace)
                return {"ok": True, "action": action, "processes": processes}
            process_id, cursor = rpc["process_id"], rpc["after_sequence"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Workspace process ID is invalid.")
            if type(cursor) is not int or not 0 <= cursor <= 2**63 - 1:
                raise ValueError("Workspace output cursor is invalid.")
            result = self.package_controller.read_process(
                workspace=workspace, process_id=process_id, after_sequence=cursor,
            )
            return {"ok": True, "action": action, **result}

        if action == "git_status":
            if set(envelope) != {"rpc"}:
                raise ValueError("Git status does not accept an approval grant.")
            workspace, _request_id = self._parse_workspace_identity(rpc, self._GIT_STATUS_FIELDS)
            if workspace.executor_uid != self.executor_uid:
                raise PermissionError("Workspace is not bound to this Executor identity.")
            process_id = rpc["process_id"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Workspace process ID is invalid.")
            result = self.package_controller.git_status(workspace=workspace, process_id=process_id)
            return {"ok": True, "action": action, **result}

        if action == "git_mutation":
            if set(envelope) != {"rpc", "grant"} or not isinstance(token, str) or not token:
                raise ValueError("Git mutation requires exactly one signed grant.")
            workspace, request_id = self._parse_workspace_identity(rpc, self._GIT_MUTATION_FIELDS)
            if workspace.executor_uid != self.executor_uid:
                raise PermissionError("Workspace is not bound to this Executor identity.")
            if rpc["operation"] != "git_operation":
                raise PermissionError("Workspace Git mutation operation is invalid.")
            process_id = rpc["process_id"]
            argv = rpc["argv"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Workspace process ID is invalid.")
            request = WorkspaceApprovalRequest.create_git_operation(
                request_id=request_id,
                argv=argv,
                project_id=workspace.project_id,
                snapshot_id=workspace.snapshot_id,
                snapshot_digest=workspace.digest,
                source_generation=workspace.source_generation,
                workspace_id=workspace.workspace_id,
                process_id=process_id,
            )
            result = self.package_controller.git_mutation(
                workspace=workspace,
                process_id=process_id,
                argv=argv,
                request=request,
                grant=SignedApprovalGrant(token),
            )
            return {"ok": True, "action": action, **result}

        if action == "stop":
            if set(envelope) != {"rpc", "grant"} or not isinstance(token, str) or not token:
                raise ValueError("Workspace stop requires exactly one signed grant.")
            workspace, request_id = self._parse_workspace_identity(rpc, self._STOP_FIELDS)
            if workspace.executor_uid != self.executor_uid:
                raise PermissionError("Workspace is not bound to this Executor identity.")
            if rpc["operation"] != "stop_process":
                raise PermissionError("Workspace stop operation is invalid.")
            process_id = rpc["process_id"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Workspace process ID is invalid.")
            request = WorkspaceApprovalRequest.create_process_stop(
                request_id=request_id, project_id=workspace.project_id,
                snapshot_id=workspace.snapshot_id, snapshot_digest=workspace.digest,
                source_generation=workspace.source_generation,
                workspace_id=workspace.workspace_id, process_id=process_id,
            )
            result = self.package_controller.stop_process(
                workspace=workspace, process_id=process_id, request=request,
                grant=SignedApprovalGrant(token),
            )
            return {"ok": True, "action": action, **result}

        raise PermissionError("Workspace process lifecycle action is not enabled.")

    def shutdown(self) -> None:
        self.package_controller.shutdown()
