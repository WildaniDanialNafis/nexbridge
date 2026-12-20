from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


_PROTOCOL_VERSION = 1
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_PROJECT_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")

_OPERATION_FIELDS: dict[str, frozenset[str]] = {
    "snapshot.create": frozenset({"project_id"}),
    "snapshot.inspect_script": frozenset({
        "project_id", "snapshot_id", "digest", "source_generation", "script_name",
    }),
    "workspace.create": frozenset({
        "project_id", "snapshot_id", "digest", "source_generation", "executor_uid",
    }),
    "workspace.open": frozenset({
        "workspace_id", "project_id", "snapshot_id", "digest", "source_generation", "executor_uid",
    }),
    "workspace.release": frozenset({"workspace_id"}),
    "workspace.abort": frozenset({"workspace_id"}),
    "publication.publish": frozenset({
        "workspace_id", "project_id", "snapshot_id", "digest", "source_generation",
        "process_id", "execution_status", "transaction_id", "workspace_digest",
    }),
    "publication.status": frozenset({"transaction_id"}),
}


@dataclass(frozen=True, slots=True)
class ProjectStoreRequest:
    request_id: str
    operation: str
    payload: dict[str, Any]

    @classmethod
    def parse(cls, value: object) -> "ProjectStoreRequest":
        if not isinstance(value, dict) or set(value) != {
            "version", "request_id", "operation", "payload",
        }:
            raise ValueError("Project Store request envelope is invalid.")
        if type(value["version"]) is not int or value["version"] != _PROTOCOL_VERSION:
            raise ValueError("Project Store protocol version is unsupported.")
        request_id = value["request_id"]
        operation = value["operation"]
        payload = value["payload"]
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Project Store request ID is invalid.")
        if not isinstance(operation, str) or operation not in _OPERATION_FIELDS:
            raise ValueError("Project Store operation is not allowed.")
        if not isinstance(payload, dict) or set(payload) != _OPERATION_FIELDS[operation]:
            raise ValueError("Project Store operation payload has missing or unknown fields.")
        _validate_payload(operation, payload)
        return cls(request_id=request_id, operation=operation, payload=dict(payload))

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": _PROTOCOL_VERSION,
            "request_id": self.request_id,
            "operation": self.operation,
            "payload": dict(self.payload),
        }


def _require_identifier(value: object, pattern: re.Pattern[str], label: str) -> None:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"Project Store {label} is invalid.")


def _validate_payload(operation: str, payload: dict[str, Any]) -> None:
    if operation in {"snapshot.create", "snapshot.inspect_script", "workspace.create", "workspace.open", "publication.publish"}:
        _require_identifier(payload["project_id"], _PROJECT_ID, "project ID")
    if operation in {"snapshot.inspect_script", "workspace.create", "workspace.open", "publication.publish"}:
        _require_identifier(payload["snapshot_id"], _OPAQUE_ID, "snapshot ID")
        _require_identifier(payload["digest"], _SHA256, "snapshot digest")
        _require_identifier(payload["source_generation"], _OPAQUE_ID, "source generation")
    if operation in {"workspace.create", "workspace.open", "publication.publish", "workspace.release", "workspace.abort"}:
        if operation != "workspace.create" or "workspace_id" in payload:
            _require_identifier(payload["workspace_id"], _OPAQUE_ID, "workspace ID")
    if operation in {"workspace.create", "workspace.open"}:
        uid = payload["executor_uid"]
        if type(uid) is not int or uid <= 0:
            raise ValueError("Project Store Executor UID is invalid.")
    if operation == "snapshot.inspect_script":
        script_name = payload["script_name"]
        if (
            not isinstance(script_name, str)
            or not re.fullmatch(r"[A-Za-z0-9:_-]{1,80}", script_name)
        ):
            raise ValueError("Project Store script name is invalid.")
    if operation == "publication.publish":
        _require_identifier(payload["process_id"], _OPAQUE_ID, "process ID")
        _require_identifier(payload["transaction_id"], _OPAQUE_ID, "transaction ID")
        _require_identifier(payload["workspace_digest"], _SHA256, "workspace digest")
        if payload["execution_status"] not in {"completed", "failed", "stopped"}:
            raise ValueError("Project Store publication requires a terminal execution status.")
    if operation == "publication.status":
        _require_identifier(payload["transaction_id"], _OPAQUE_ID, "transaction ID")


def authorize_project_store_peer(
    operation: str,
    peer_uid: int,
    *,
    broker_uid: int,
    executor_uid: int,
) -> None:
    """Enforce the initial operation-to-service-identity matrix."""
    if (
        type(peer_uid) is not int or peer_uid < 0
        or type(broker_uid) is not int or broker_uid <= 0
        or type(executor_uid) is not int or executor_uid <= 0
        or broker_uid == executor_uid
    ):
        raise ValueError("Project Store peer identity configuration is invalid.")
    broker_operations = {"snapshot.create", "snapshot.inspect_script", "workspace.create", "workspace.abort"}
    executor_operations = {"workspace.open", "workspace.release", "publication.publish"}
    shared_operations = {"publication.status"}
    if operation in broker_operations:
        expected = broker_uid
    elif operation in executor_operations:
        expected = executor_uid
    elif operation in shared_operations:
        if peer_uid in {broker_uid, executor_uid}:
            return
        raise PermissionError("Project Store peer UID is not authorized for this operation.")
    else:
        raise PermissionError("Project Store operation is not authorized.")
    if peer_uid != expected:
        raise PermissionError("Project Store peer UID is not authorized for this operation.")
