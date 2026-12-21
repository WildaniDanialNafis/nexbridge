from __future__ import annotations

import asyncio
import os
import re
import stat
import time
import sqlite3
import socket
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

from .approval_broker import ApprovalPrompt, OwnerApprovalBroker
from .approval_protocol import ApprovalRequest, HMACGrantAuthority, ONE_SHOT_OPERATIONS, canonical_project_path
from .project_store_client import BoundWorkspace, ProjectStoreClient, SnapshotScript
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
        project_store_client: ProjectStoreClient | None = None,
        state_dir: Path | None = None,
    ) -> None:
        if type(agent_uid) is not int or agent_uid < 0:
            raise ValueError("Agent UID tidak valid.")
        if type(executor_uid) is not int or executor_uid < 0:
            raise ValueError("Executor UID tidak valid.")
        self.socket_address = _abstract_address(socket_name)
        if not isinstance(executor_socket_name, str) or not executor_socket_name:
            raise ValueError("Executor socket path is required.")
        if executor_socket_name.startswith("@"):
            _abstract_address(executor_socket_name)
        else:
            executor_path = Path(executor_socket_name)
            if not executor_path.is_absolute() or executor_path.is_symlink() or executor_path.parent.is_symlink():
                raise ValueError("Executor filesystem socket must be absolute and must not traverse symlinks.")
            self.executor_socket_name = str(executor_path)
        if executor_socket_name.startswith("@"):
            self.executor_socket_name = executor_socket_name
        self.agent_uid = agent_uid
        self.executor_uid = executor_uid
        self.granted_root = Path(granted_root)
        self.authority = authority
        self.project_store_client = project_store_client
        selected_state_dir = Path(state_dir) if state_dir is not None else self.granted_root.parent / ".nexbridge-broker-state"
        if not selected_state_dir.is_absolute() or selected_state_dir.is_symlink():
            raise ValueError("Broker state directory must be absolute and must not be a symlink.")
        selected_state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        state_info = selected_state_dir.lstat()
        if not stat.S_ISDIR(state_info.st_mode) or state_info.st_uid != os.geteuid() or stat.S_IMODE(state_info.st_mode) != 0o700:
            raise PermissionError("Broker state directory must be private and owned by the Broker identity.")
        self.state_dir = selected_state_dir
        self.state_database = self.state_dir / "broker-state.sqlite3"
        self._initialize_state_database()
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
        self._workspace_by_process_id: dict[str, BoundWorkspace] = self._load_workspace_mappings()
        self._workspace_lock = threading.RLock()

    def _validate_project_id(self, project_name: str) -> str:
        """Validate an opaque project ID without resolving or touching its source path."""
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
        return project_name

    def _validate_project(self, project_name: str) -> Path:
        """Legacy one-shot validation; workspace RPCs must never call this."""
        project_id = self._validate_project_id(project_name)
        return canonical_project_path(self.granted_root / project_id, self.granted_root)

    @staticmethod
    def _validate_request_id(request_id: str) -> None:
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("Request ID broker tidak valid.")

    def _initialize_state_database(self) -> None:
        try:
            with closing(sqlite3.connect(self.state_database, timeout=5)) as database, database:
                database.execute("PRAGMA journal_mode=DELETE")
                database.execute("PRAGMA synchronous=FULL")
                database.execute("CREATE TABLE IF NOT EXISTS claimed_requests (request_id TEXT PRIMARY KEY, claimed_at REAL NOT NULL)")
                database.execute("CREATE TABLE IF NOT EXISTS process_workspaces (process_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, project_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, digest TEXT NOT NULL, source_generation TEXT NOT NULL, executor_uid INTEGER NOT NULL)")
        except sqlite3.Error as exc:
            raise RuntimeError("Broker durable state database could not be initialized.") from exc
        info = self.state_database.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise PermissionError("Broker durable state database is not a trusted regular file.")
        os.chmod(self.state_database, 0o600)

    def _load_workspace_mappings(self) -> dict[str, BoundWorkspace]:
        with closing(sqlite3.connect(self.state_database, timeout=5)) as database, database:
            rows = database.execute("SELECT process_id, workspace_id, project_id, snapshot_id, digest, source_generation, executor_uid FROM process_workspaces").fetchall()
        return {
            row[0]: BoundWorkspace(workspace_id=row[1], project_id=row[2], snapshot_id=row[3], digest=row[4], source_generation=row[5], executor_uid=row[6])
            for row in rows
        }

    def _persist_workspace_mapping(self, process_id: str, workspace: BoundWorkspace) -> None:
        with closing(sqlite3.connect(self.state_database, timeout=5, isolation_level=None)) as database, database:
            database.execute("BEGIN IMMEDIATE")
            database.execute(
                "INSERT INTO process_workspaces (process_id, workspace_id, project_id, snapshot_id, digest, source_generation, executor_uid) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (process_id, workspace.workspace_id, workspace.project_id, workspace.snapshot_id, workspace.digest, workspace.source_generation, workspace.executor_uid),
            )
            database.execute("COMMIT")

    def _claim_request_id(self, request_id: str) -> None:
        self._validate_request_id(request_id)
        with self._seen_lock:
            if request_id in self._seen_request_ids:
                raise PermissionError("Request ID broker sudah pernah diproses.")
            try:
                with closing(sqlite3.connect(self.state_database, timeout=5, isolation_level=None)) as database, database:
                    database.execute("BEGIN IMMEDIATE")
                    (count,) = database.execute("SELECT COUNT(*) FROM claimed_requests").fetchone()
                    if count >= 10_000:
                        database.execute("ROLLBACK")
                        raise RuntimeError("Kapasitas replay guard broker penuh; broker harus direstart.")
                    database.execute("INSERT INTO claimed_requests (request_id, claimed_at) VALUES (?, ?)", (request_id, time.time()))
                    database.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                raise PermissionError("Request ID broker sudah pernah diproses.") from exc
            except sqlite3.Error as exc:
                raise RuntimeError("Broker replay protection storage failed closed.") from exc
            self._seen_request_ids.add(request_id)

    def _abort_unstarted_workspace(self, workspace: BoundWorkspace) -> None:
        if self.project_store_client is None:
            return
        abort = getattr(self.project_store_client, "abort_workspace", None)
        if callable(abort):
            abort(workspace_id=workspace.workspace_id)
            return
        # Compatibility for narrow test doubles; production clients use the
        # Broker-only abort operation, never the Executor release operation.
        release = getattr(self.project_store_client, "release_workspace", None)
        if callable(release):
            release(workspace=workspace, executor_uid=workspace.executor_uid)

    def _snapshot_script(self, project_name: str, argv: list[str]) -> SnapshotScript:
        if (
            len(argv) != 3
            or not isinstance(argv[2], str)
            or self.project_store_client is None
        ):
            raise PermissionError("Package script approval requires the authenticated Project Store.")
        return self.project_store_client.inspect_script(
            project_id=project_name,
            script_name=argv[2],
        )

    async def _approve_and_execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        project = self._validate_project(payload["project"])
        snapshot_script = (
            self._snapshot_script(payload["project"], payload["argv"])
            if payload["operation"] == "package_script"
            else None
        )
        grant = await self.broker.approve(
            request_id=payload["request_id"],
            project_name=payload["project"],
            operation=payload["operation"],
            argv=payload["argv"],
            operator_email=payload["operator_email"],
            snapshot_script=snapshot_script,
        )
        request = ApprovalRequest.create(
            request_id=payload["request_id"],
            project_path=project,
            granted_root=self.granted_root,
            operation=payload["operation"],
            argv=payload["argv"],
            working_directory=project,
            package_manifest_sha256=(
                snapshot_script.package_json_sha256 if snapshot_script is not None else None
            ),
            snapshot_id=snapshot_script.snapshot_id if snapshot_script is not None else None,
            snapshot_digest=snapshot_script.digest if snapshot_script is not None else None,
            source_generation=snapshot_script.source_generation if snapshot_script is not None else None,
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
        if action not in {"start", "read", "list", "stop", "git_status", "git_mutation"}:
            raise ValueError("Broker process RPC action tidak dikenal.")
        if self.project_store_client is None:
            raise PermissionError("Workspace process lifecycle requires the authenticated Project Store.")

        if action == "start":
            required = {"action", "request_id", "project", "argv", "operator_email"}
            if set(payload) != required:
                raise ValueError("Skema broker process start tidak valid.")
            if (
                not isinstance(payload["argv"], list)
                or len(payload["argv"]) != 3
                or any(not isinstance(value, str) for value in payload["argv"])
            ):
                raise ValueError("Argumen package script tidak valid.")
            if payload["operator_email"] is not None and not isinstance(payload["operator_email"], str):
                raise ValueError("Metadata operator tidak valid.")
            self._validate_project_id(payload["project"])
            self._claim_request_id(payload["request_id"])
            snapshot_script = self._snapshot_script(payload["project"], payload["argv"])
            workspace = self.project_store_client.create_workspace(
                snapshot_script,
                executor_uid=self.executor_uid,
            )
            try:
                grant = await self.broker.approve_workspace(
                    request_id=payload["request_id"],
                    workspace=workspace,
                    argv=payload["argv"],
                    operator_email=payload["operator_email"],
                    snapshot_script=snapshot_script,
                )
            except BaseException:
                self._abort_unstarted_workspace(workspace)
                raise
            rpc = {
                "action": "start",
                "request_id": payload["request_id"],
                "operation": "package_script",
                "argv": payload["argv"],
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "snapshot_digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
                "package_manifest_sha256": snapshot_script.package_json_sha256,
            }
            try:
                result = await execute_process_rpc(
                    socket_path=Path(self.executor_socket_name),
                    executor_uid=self.executor_uid,
                    rpc=rpc,
                    grant=grant,
                )
            except BaseException:
                self._abort_unstarted_workspace(workspace)
                raise
            if isinstance(result, dict) and result.get("ok") is False:
                diagnostic = result.get("diagnostic")
                detail = ": " + diagnostic if isinstance(diagnostic, str) and diagnostic else ""
                error_code = result.get("error", "unknown")
                raise RuntimeError("Executor rejected workspace process start (" + str(error_code) + ")" + detail)
            process_id = result.get("process_id") if isinstance(result, dict) else None
            if (
                not isinstance(result, dict)
                or result.get("ok") is not True
                or not isinstance(process_id, str)
                or not _PROCESS_ID.fullmatch(process_id)
            ):
                raise RuntimeError("Executor did not return a valid workspace process identity.")
            with self._workspace_lock:
                if process_id in self._workspace_by_process_id:
                    raise RuntimeError("Executor returned a duplicate process ID.")
                self._persist_workspace_mapping(process_id, workspace)
                self._workspace_by_process_id[process_id] = workspace
            return result

        if action == "git_status":
            required = {"action", "request_id", "project", "process_id"}
            if set(payload) != required:
                raise ValueError("Skema broker Git status tidak valid.")
            process_id = payload["process_id"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Process ID broker tidak valid.")
            self._validate_project_id(payload["project"])
            self._claim_request_id(payload["request_id"])
            with self._workspace_lock:
                workspace = self._workspace_by_process_id.get(process_id)
            if workspace is None or workspace.project_id != payload["project"]:
                raise PermissionError("Git status workspace is not registered to this project.")
            rpc = {
                "action": "git_status",
                "request_id": payload["request_id"],
                "process_id": process_id,
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "snapshot_digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
            }
            return await execute_process_rpc(
                socket_path=Path(self.executor_socket_name),
                executor_uid=self.executor_uid,
                rpc=rpc,
            )

        if action == "git_mutation":
            required = {"action", "request_id", "project", "process_id", "argv", "operator_email"}
            if set(payload) != required:
                raise ValueError("Skema broker Git mutation tidak valid.")
            process_id = payload["process_id"]
            argv = payload["argv"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Process ID broker tidak valid.")
            if not isinstance(argv, list) or any(not isinstance(value, str) for value in argv):
                raise ValueError("Argumen Git mutation tidak valid.")
            if payload["operator_email"] is not None and not isinstance(payload["operator_email"], str):
                raise ValueError("Metadata operator tidak valid.")
            self._validate_project_id(payload["project"])
            self._claim_request_id(payload["request_id"])
            with self._workspace_lock:
                workspace = self._workspace_by_process_id.get(process_id)
            if workspace is None or workspace.project_id != payload["project"]:
                raise PermissionError("Git mutation workspace is not registered to this project.")
            grant = await self.broker.approve_workspace_git(
                request_id=payload["request_id"],
                workspace=workspace,
                process_id=process_id,
                argv=argv,
                operator_email=payload["operator_email"],
            )
            rpc = {
                "action": "git_mutation",
                "request_id": payload["request_id"],
                "operation": "git_operation",
                "process_id": process_id,
                "argv": argv,
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "snapshot_digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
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
            self._validate_project_id(payload["project"])
            self._claim_request_id(payload["request_id"])
            with self._workspace_lock:
                workspace = self._workspace_by_process_id.get(process_id)
            if workspace is None or workspace.project_id != payload["project"]:
                raise PermissionError("Process is not registered to this project in the current Broker session.")
            grant = await self.broker.approve_workspace_process_stop(
                request_id=payload["request_id"],
                workspace=workspace,
                process_id=process_id,
                operator_email=payload["operator_email"],
            )
            rpc = {
                "action": "stop",
                "request_id": payload["request_id"],
                "operation": "stop_process",
                "process_id": process_id,
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "snapshot_digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
            }
            result = await execute_process_rpc(
                socket_path=Path(self.executor_socket_name),
                executor_uid=self.executor_uid,
                rpc=rpc,
                grant=grant,
            )
            # Keep the mapping after stop so read/list can still retrieve final
            # output and terminal status for this process during this Broker session.
            return result

        if action == "read":
            required = {"action", "request_id", "project", "process_id", "after_sequence"}
            if set(payload) != required:
                raise ValueError("Skema broker process read tidak valid.")
            process_id = payload["process_id"]
            if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
                raise ValueError("Process ID broker tidak valid.")
            cursor = payload["after_sequence"]
            if type(cursor) is not int or not 0 <= cursor <= _MAX_CURSOR:
                raise ValueError("Cursor process read tidak valid.")
            self._claim_request_id(payload["request_id"])
            self._validate_project_id(payload["project"])
            with self._workspace_lock:
                workspace = self._workspace_by_process_id.get(process_id)
            if workspace is None or workspace.project_id != payload["project"]:
                raise PermissionError("Process is not registered to this project in the current Broker session.")
            rpc = {
                "action": "read",
                "request_id": payload["request_id"],
                "process_id": process_id,
                "after_sequence": cursor,
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "snapshot_digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
            }
            return await execute_process_rpc(
                socket_path=Path(self.executor_socket_name),
                executor_uid=self.executor_uid,
                rpc=rpc,
            )

        required = {"action", "request_id", "project"}
        if set(payload) != required:
            raise ValueError("Skema broker process list tidak valid.")
        self._claim_request_id(payload["request_id"])
        self._validate_project_id(payload["project"])
        with self._workspace_lock:
            workspaces = {
                workspace.workspace_id: workspace
                for workspace in self._workspace_by_process_id.values()
                if workspace.project_id == payload["project"]
            }
        processes: list[dict[str, Any]] = []
        for workspace in workspaces.values():
            rpc = {
                "action": "list",
                "request_id": payload["request_id"],
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "snapshot_digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
            }
            result = await execute_process_rpc(
                socket_path=Path(self.executor_socket_name),
                executor_uid=self.executor_uid,
                rpc=rpc,
            )
            if not isinstance(result, dict) or result.get("ok") is not True or not isinstance(result.get("processes"), list):
                raise RuntimeError("Executor returned an invalid workspace process list.")
            processes.extend(result["processes"])
        processes.sort(key=lambda item: str(item.get("started_at", "")), reverse=True)
        return {"ok": True, "processes": processes}


    def _handle(self, connection: socket.socket) -> None:
        peer = peer_credentials(connection)
        if peer.uid != self.agent_uid:
            raise PermissionError("UID Agent tidak diizinkan.")
        payload = receive_json(connection)
        if not isinstance(payload, dict) or "action" not in payload:
            raise PermissionError("Legacy path-based execution requests are disabled.")
        result = asyncio.run(self._process_rpc(payload))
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
                            response = {"ok": False, "error": type(exc).__name__}
                            if os.environ.get("NEXBRIDGE_E2E_DIAGNOSTICS") == "1":
                                response["diagnostic"] = str(exc)
                            send_json(connection, response)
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
