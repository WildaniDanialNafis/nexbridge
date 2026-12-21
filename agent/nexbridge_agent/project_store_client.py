from __future__ import annotations

import fcntl
import os
import re
import stat
import secrets
import socket
from dataclasses import dataclass
from pathlib import Path

from .unix_ipc import peer_credentials, receive_json, receive_json_with_optional_fd, send_json

_PROJECT_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_SCRIPT_NAME = re.compile(r"^[A-Za-z0-9:_-]{1,80}$")


@dataclass(frozen=True, slots=True)
class SnapshotIdentity:
    project_id: str
    snapshot_id: str
    digest: str
    source_generation: str
    file_count: int
    total_bytes: int


@dataclass(frozen=True, slots=True)
class SnapshotScript(SnapshotIdentity):
    script_name: str
    script_body: str
    package_json_sha256: str


@dataclass(frozen=True, slots=True)
class BoundWorkspace:
    workspace_id: str
    project_id: str
    snapshot_id: str
    digest: str
    source_generation: str
    executor_uid: int


class ProjectStoreClient:
    """Peer-authenticated Project Store client for Broker and Executor operations."""

    def __init__(
        self,
        *,
        socket_path: Path,
        expected_uid: int,
        workspace_socket_path: Path | None = None,
    ) -> None:
        path = Path(socket_path)
        workspace_path = path if workspace_socket_path is None else Path(workspace_socket_path)
        if (
            not path.is_absolute()
            or path.is_symlink()
            or path.parent.is_symlink()
            or not path.parent.is_dir()
            or path.parent.resolve(strict=True) != path.parent
        ):
            raise ValueError("Project Store socket path must be absolute and have a real parent directory.")
        if (
            not workspace_path.is_absolute()
            or workspace_path.is_symlink()
            or workspace_path.parent.is_symlink()
            or not workspace_path.parent.is_dir()
            or workspace_path.parent.resolve(strict=True) != workspace_path.parent
        ):
            raise ValueError("Project Store workspace socket must be absolute and have a real parent directory.")
        if type(expected_uid) is not int or expected_uid <= 0:
            raise ValueError("Project Store UID must be a non-root integer.")
        self.socket_path = path
        self.workspace_socket_path = workspace_path
        self.expected_uid = expected_uid

    def _request(self, operation: str, payload: dict[str, object], *, workspace_socket: bool = False) -> dict[str, object]:
        request_id = secrets.token_hex(16)
        envelope = {
            "version": 1,
            "request_id": request_id,
            "operation": operation,
            "payload": payload,
        }
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5.0)
            connection.connect(str(self.workspace_socket_path if workspace_socket else self.socket_path))
            peer = peer_credentials(connection)
            if peer.uid != self.expected_uid:
                raise PermissionError("Connected socket is not the configured Project Store identity.")
            send_json(connection, envelope)
            response = receive_json(connection)
        if (
            not isinstance(response, dict)
            or set(response) != {"version", "request_id", "ok", "result"}
            or type(response["version"]) is not int
            or response["version"] != 1
            or response["request_id"] != request_id
            or response["ok"] is not True
            or not isinstance(response["result"], dict)
        ):
            code = response.get("error_code") if isinstance(response, dict) else None
            diagnostic = response.get("diagnostic") if isinstance(response, dict) else None
            detail = f": {diagnostic}" if os.environ.get("NEXBRIDGE_E2E_DIAGNOSTICS") == "1" and isinstance(diagnostic, str) else ""
            raise PermissionError(f"Project Store rejected the request ({code or 'invalid response'}){detail}.")
        return response["result"]

    def create_snapshot(self, *, project_id: str) -> SnapshotIdentity:
        if not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id):
            raise ValueError("Project Store project ID is invalid.")
        snapshot = self._request("snapshot.create", {"project_id": project_id})
        expected_fields = {
            "project_id", "snapshot_id", "digest", "source_generation", "file_count", "total_bytes",
        }
        if (
            set(snapshot) != expected_fields
            or snapshot.get("project_id") != project_id
            or not isinstance(snapshot.get("snapshot_id"), str)
            or not _OPAQUE_ID.fullmatch(snapshot["snapshot_id"])
            or not isinstance(snapshot.get("digest"), str)
            or not _SHA256.fullmatch(snapshot["digest"])
            or not isinstance(snapshot.get("source_generation"), str)
            or not _SHA256.fullmatch(snapshot["source_generation"])
            or type(snapshot.get("file_count")) is not int
            or snapshot["file_count"] < 1
            or type(snapshot.get("total_bytes")) is not int
            or snapshot["total_bytes"] < 0
        ):
            raise PermissionError("Project Store returned invalid snapshot identity metadata.")
        return SnapshotIdentity(
            project_id=project_id,
            snapshot_id=snapshot["snapshot_id"],
            digest=snapshot["digest"],
            source_generation=snapshot["source_generation"],
            file_count=snapshot["file_count"],
            total_bytes=snapshot["total_bytes"],
        )

    def inspect_script(self, *, project_id: str, script_name: str) -> SnapshotScript:
        if not isinstance(script_name, str) or not _SCRIPT_NAME.fullmatch(script_name):
            raise ValueError("Project Store script name is invalid.")
        snapshot = self.create_snapshot(project_id=project_id)
        inspected = self._request(
            "snapshot.inspect_script",
            {
                "project_id": project_id,
                "snapshot_id": snapshot.snapshot_id,
                "digest": snapshot.digest,
                "source_generation": snapshot.source_generation,
                "script_name": script_name,
            },
        )
        if (
            set(inspected) != {
                "project_id", "snapshot_id", "digest", "source_generation",
                "script_name", "script_body", "package_json_sha256",
            }
            or inspected.get("project_id") != project_id
            or inspected.get("snapshot_id") != snapshot.snapshot_id
            or inspected.get("digest") != snapshot.digest
            or inspected.get("source_generation") != snapshot.source_generation
            or inspected.get("script_name") != script_name
            or not isinstance(inspected.get("script_body"), str)
            or len(inspected["script_body"]) > 8_000
            or not isinstance(inspected.get("package_json_sha256"), str)
            or not _SHA256.fullmatch(inspected["package_json_sha256"])
        ):
            raise PermissionError("Project Store returned script data outside the requested snapshot binding.")
        return SnapshotScript(
            project_id=snapshot.project_id,
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            file_count=snapshot.file_count,
            total_bytes=snapshot.total_bytes,
            script_name=script_name,
            script_body=inspected["script_body"],
            package_json_sha256=inspected["package_json_sha256"],
        )


    def create_workspace(self, snapshot: SnapshotIdentity, *, executor_uid: int) -> BoundWorkspace:
        if not isinstance(snapshot, SnapshotIdentity) or type(executor_uid) is not int or executor_uid <= 0:
            raise ValueError("Snapshot-bound workspace request is invalid.")
        result = self._request(
            "workspace.create",
            {
                "project_id": snapshot.project_id,
                "snapshot_id": snapshot.snapshot_id,
                "digest": snapshot.digest,
                "source_generation": snapshot.source_generation,
                "executor_uid": executor_uid,
            },
        )
        expected_fields = {
            "workspace_id", "project_id", "snapshot_id", "digest",
            "source_generation", "executor_uid",
        }
        if (
            set(result) != expected_fields
            or result.get("project_id") != snapshot.project_id
            or result.get("snapshot_id") != snapshot.snapshot_id
            or result.get("digest") != snapshot.digest
            or result.get("source_generation") != snapshot.source_generation
            or result.get("executor_uid") != executor_uid
            or not isinstance(result.get("workspace_id"), str)
            or not _OPAQUE_ID.fullmatch(result["workspace_id"])
        ):
            raise PermissionError("Project Store returned a workspace outside the approved snapshot binding.")
        return BoundWorkspace(
            workspace_id=result["workspace_id"],
            project_id=snapshot.project_id,
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=executor_uid,
        )

    def open_workspace(self, workspace: BoundWorkspace) -> int:
        if not isinstance(workspace, BoundWorkspace):
            raise ValueError("Bound workspace identity is required.")
        request_id = secrets.token_hex(16)
        envelope = {
            "version": 1,
            "request_id": request_id,
            "operation": "workspace.open",
            "payload": {
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
            },
        }
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5.0)
            connection.connect(str(self.workspace_socket_path))
            peer = peer_credentials(connection)
            if peer.uid != self.expected_uid:
                raise PermissionError("Connected socket is not the configured Project Store identity.")
            send_json(connection, envelope)
            response, descriptor = receive_json_with_optional_fd(connection)
        try:
            if (
                not isinstance(response, dict)
                or type(response.get("version")) is not int
                or response.get("version") != 1
                or response.get("request_id") != request_id
                or response.get("ok") is not True
                or not isinstance(response.get("result"), dict)
            ):
                code = response.get("error_code") if isinstance(response, dict) else None
                diagnostic = response.get("diagnostic") if isinstance(response, dict) else None
                detail = ": " + diagnostic if isinstance(diagnostic, str) and diagnostic else ""
                raise PermissionError("Project Store rejected workspace open (" + str(code or "invalid response") + ")" + detail + ".")
            expected = {
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
            }
            if response["result"] != expected or descriptor is None:
                raise PermissionError("Project Store workspace descriptor identity is invalid.")
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISDIR(metadata.st_mode)
                or metadata.st_uid != self.expected_uid
            ):
                raise PermissionError("Project Store workspace descriptor is not owned by the authenticated Project Store service.")
            flags = fcntl.fcntl(descriptor, fcntl.F_GETFD)
            if not flags & fcntl.FD_CLOEXEC:
                fcntl.fcntl(descriptor, fcntl.F_SETFD, flags | fcntl.FD_CLOEXEC)
            return descriptor
        except Exception:
            if descriptor is not None:
                os.close(descriptor)
            raise

    def abort_workspace(self, *, workspace_id: str) -> bool:
        if not isinstance(workspace_id, str) or not _OPAQUE_ID.fullmatch(workspace_id):
            raise ValueError("Project Store workspace ID is invalid.")
        result = self._request("workspace.abort", {"workspace_id": workspace_id})
        if set(result) != {"workspace_id", "aborted"} or result["workspace_id"] != workspace_id or type(result["aborted"]) is not bool:
            raise PermissionError("Project Store returned invalid workspace-abort metadata.")
        return result["aborted"]

    def release_workspace(self, *, workspace_id: str) -> bool:
        if not isinstance(workspace_id, str) or not _OPAQUE_ID.fullmatch(workspace_id):
            raise ValueError("Project Store workspace ID is invalid.")
        result = self._request("workspace.release", {"workspace_id": workspace_id}, workspace_socket=True)
        if set(result) != {"workspace_id", "released"} or result["workspace_id"] != workspace_id or type(result["released"]) is not bool:
            raise PermissionError("Project Store returned invalid workspace-release metadata.")
        return result["released"]

    def publish_workspace(
        self,
        *,
        workspace_id: str,
        project_id: str,
        snapshot_id: str,
        digest: str,
        source_generation: str,
        process_id: str,
        execution_status: str,
        transaction_id: str,
    ) -> dict[str, object]:
        payload = {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "snapshot_id": snapshot_id,
            "digest": digest,
            "source_generation": source_generation,
            "process_id": process_id,
            "execution_status": execution_status,
            "transaction_id": transaction_id,
        }
        result = self._request("publication.publish", payload, workspace_socket=True)
        if (
            result.get("transaction_id") != transaction_id
            or result.get("execution_status") != execution_status
            or result.get("publication_status") not in {"published", "committed", "conflict"}
        ):
            raise PermissionError("Project Store returned invalid publication status metadata.")
        return result

    def publication_status(self, *, transaction_id: str) -> dict[str, object]:
        if not isinstance(transaction_id, str) or not _OPAQUE_ID.fullmatch(transaction_id):
            raise ValueError("Project Store transaction ID is invalid.")
        result = self._request("publication.status", {"transaction_id": transaction_id}, workspace_socket=True)
        if result.get("transaction_id") != transaction_id:
            raise PermissionError("Project Store returned a different publication transaction.")
        return result
