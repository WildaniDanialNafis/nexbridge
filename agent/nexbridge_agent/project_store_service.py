from __future__ import annotations

import os
import socket
import stat
import threading
from pathlib import Path
from typing import Any

from .project_store import ProjectStore, ProjectStoreError
from .project_store_protocol import ProjectStoreRequest, authorize_project_store_peer
from .service_runtime import reject_extended_acl
from .unix_ipc import peer_credentials, receive_json, send_json, send_json_with_fd

_PROTOCOL_VERSION = 1
_MAX_CLIENT_SECONDS = 5.0


class ProjectStoreUnixServer:
    """Authenticated, bounded Unix-socket endpoint for the Project Store.

    The first vertical slice deliberately exposes snapshot.create only.
    Other protocol operations are rejected until their storage and lifecycle
    invariants are implemented; authorization alone never enables an operation.
    """

    def __init__(
        self,
        *,
        socket_path: Path,
        store: ProjectStore,
        allowed_projects: set[str] | frozenset[str],
        broker_uid: int,
        executor_uid: int,
        socket_gid: int,
    ) -> None:
        self.socket_path = Path(socket_path)
        if not self.socket_path.is_absolute() or self.socket_path.is_symlink():
            raise ValueError("Project Store socket path must be absolute and non-symlink.")
        parent = self.socket_path.parent
        if parent.is_symlink() or not parent.is_dir() or parent.resolve(strict=True) != parent:
            raise ValueError("Project Store socket parent must be an existing real directory.")
        parent_info = parent.stat()
        parent_mode = stat.S_IMODE(parent_info.st_mode)
        if (
            parent_info.st_uid != os.geteuid()
            or parent_info.st_gid != socket_gid
            or parent_mode != 0o710
        ):
            raise PermissionError(
                "Project Store socket parent must be service-owned, broker-group traversable, and not group/world writable."
            )
        reject_extended_acl(parent, "Project Store socket parent")
        if len(os.fsencode(self.socket_path)) >= 108:
            raise ValueError("Project Store socket path exceeds the Linux AF_UNIX path limit.")
        if self.socket_path.exists() or self.socket_path.is_symlink():
            raise FileExistsError("Project Store socket path already exists; stale sockets require explicit inspection.")
        if (
            type(broker_uid) is not int
            or broker_uid <= 0
            or type(executor_uid) is not int
            or executor_uid <= 0
            or broker_uid == executor_uid
            or type(socket_gid) is not int
            or socket_gid < 0
        ):
            raise ValueError("Project Store service identity configuration is invalid.")
        if not isinstance(allowed_projects, (set, frozenset)) or not allowed_projects:
            raise ValueError("Project Store requires a non-empty explicit project allowlist.")
        self.store = store
        store_lock = getattr(store, "_service_socket_lock", None)
        if store_lock is None:
            store_lock = threading.RLock()
            setattr(store, "_service_socket_lock", store_lock)
        self._store_lock = store_lock
        self._ready = threading.Event()
        self.allowed_projects = frozenset(allowed_projects)
        for project_id in self.allowed_projects:
            ProjectStore._validate_project_id(project_id)
        self.broker_uid = broker_uid
        self.executor_uid = executor_uid
        self.socket_gid = socket_gid
        self._server: socket.socket | None = None
        self._stop = threading.Event()
        self._bound_identity: tuple[int, int] | None = None

    def _dispatch(self, request: ProjectStoreRequest, peer_uid: int) -> dict[str, Any]:
        authorize_project_store_peer(
            request.operation,
            peer_uid,
            broker_uid=self.broker_uid,
            executor_uid=self.executor_uid,
        )
        if request.operation == "snapshot.create":
            project_id = request.payload["project_id"]
            if project_id not in self.allowed_projects:
                raise PermissionError("Project is not in the Project Store allowlist.")
            snapshot = self.store.create_snapshot(project_id)
            return {
                "project_id": snapshot.project_id,
                "snapshot_id": snapshot.snapshot_id,
                "digest": snapshot.digest,
                "source_generation": snapshot.source_generation,
                "file_count": snapshot.file_count,
                "total_bytes": snapshot.total_bytes,
            }
        if request.operation == "snapshot.inspect_script":
            project_id = request.payload["project_id"]
            if project_id not in self.allowed_projects:
                raise PermissionError("Project is not in the Project Store allowlist.")
            script_body, package_sha256 = self.store.inspect_package_script(
                project_id=project_id,
                snapshot_id=request.payload["snapshot_id"],
                digest=request.payload["digest"],
                source_generation=request.payload["source_generation"],
                script_name=request.payload["script_name"],
            )
            return {
                "project_id": project_id,
                "snapshot_id": request.payload["snapshot_id"],
                "digest": request.payload["digest"],
                "source_generation": request.payload["source_generation"],
                "script_name": request.payload["script_name"],
                "script_body": script_body,
                "package_json_sha256": package_sha256,
            }
        if request.operation == "workspace.create":
            project_id = request.payload["project_id"]
            if project_id not in self.allowed_projects:
                raise PermissionError("Project is not in the Project Store allowlist.")
            if request.payload["executor_uid"] != self.executor_uid:
                raise PermissionError("Workspace target Executor identity is not configured.")
            workspace = self.store.create_bound_workspace(
                project_id=project_id,
                snapshot_id=request.payload["snapshot_id"],
                digest=request.payload["digest"],
                source_generation=request.payload["source_generation"],
                executor_uid=request.payload["executor_uid"],
            )
            return {
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "executor_uid": workspace.executor_uid,
            }
        if request.operation == "workspace.release":
            released = self.store.release_bound_workspace(
                workspace_id=request.payload["workspace_id"],
                executor_uid=peer_uid,
            )
            return {
                "workspace_id": request.payload["workspace_id"],
                "released": released,
            }
        if request.operation == "workspace.abort":
            aborted = self.store.abort_bound_workspace(
                workspace_id=request.payload["workspace_id"],
                allowed_projects=self.allowed_projects,
            )
            return {
                "workspace_id": request.payload["workspace_id"],
                "aborted": aborted,
            }
        if request.operation == "publication.publish":
            if request.payload["project_id"] not in self.allowed_projects:
                raise PermissionError("Project Store publication project is not allowlisted.")
            return self.store.publish_workspace(
                workspace_id=request.payload["workspace_id"],
                project_id=request.payload["project_id"],
                snapshot_id=request.payload["snapshot_id"],
                digest=request.payload["digest"],
                source_generation=request.payload["source_generation"],
                process_id=request.payload["process_id"],
                executor_uid=peer_uid,
                execution_status=request.payload["execution_status"],
                transaction_id=request.payload["transaction_id"],
            )
        if request.operation == "publication.status":
            return self.store.publication_status(
                transaction_id=request.payload["transaction_id"],
            )
        raise NotImplementedError("Project Store operation is not enabled by this service version.")

    @staticmethod
    def _error_response(request_id: str | None, code: str) -> dict[str, Any]:
        return {
            "version": _PROTOCOL_VERSION,
            "request_id": request_id,
            "ok": False,
            "error_code": code,
        }

    def _peer_credentials(self, connection: socket.socket):
        """Resolve the connected peer identity; overridable only by isolated test servers."""
        return peer_credentials(connection)

    def handle_connection(self, connection: socket.socket) -> None:
        request_id: str | None = None
        workspace_fd: int | None = None
        try:
            peer = self._peer_credentials(connection)
            raw = receive_json(connection)
            request = ProjectStoreRequest.parse(raw)
            request_id = request.request_id
            if request.operation == "workspace.open":
                authorize_project_store_peer(
                    request.operation, peer.uid,
                    broker_uid=self.broker_uid, executor_uid=self.executor_uid,
                )
                if request.payload["project_id"] not in self.allowed_projects:
                    raise PermissionError("Project is not in the Project Store allowlist.")
                if request.payload["executor_uid"] != self.executor_uid:
                    raise PermissionError("Workspace target Executor identity is not configured.")
                with self._store_lock:
                    workspace_fd = self.store.open_bound_workspace_fd(
                        workspace_id=request.payload["workspace_id"],
                        project_id=request.payload["project_id"],
                        snapshot_id=request.payload["snapshot_id"],
                        digest=request.payload["digest"],
                        source_generation=request.payload["source_generation"],
                        executor_uid=request.payload["executor_uid"],
                    )
                result = {
                    "workspace_id": request.payload["workspace_id"],
                    "project_id": request.payload["project_id"],
                    "snapshot_id": request.payload["snapshot_id"],
                    "digest": request.payload["digest"],
                    "source_generation": request.payload["source_generation"],
                    "executor_uid": request.payload["executor_uid"],
                }
            else:
                with self._store_lock:
                    result = self._dispatch(request, peer.uid)
            response = {
                "version": _PROTOCOL_VERSION,
                "request_id": request_id,
                "ok": True,
                "result": result,
            }
        except PermissionError:
            response = self._error_response(request_id, "not_authorized")
        except ValueError:
            response = self._error_response(request_id, "invalid_request")
        except NotImplementedError:
            response = self._error_response(request_id, "operation_unavailable")
        except ProjectStoreError as exc:
            response = self._error_response(request_id, "snapshot_rejected")
            if os.environ.get("NEXBRIDGE_E2E_DIAGNOSTICS") == "1":
                response["diagnostic"] = str(exc)
        except (OSError, ConnectionError, TimeoutError) as exc:
            if os.environ.get("NEXBRIDGE_E2E_DIAGNOSTICS") != "1":
                return
            response = self._error_response(request_id, "io_failure")
            response["diagnostic"] = str(exc)
        except Exception:
            response = self._error_response(request_id, "internal_error")
        try:
            if workspace_fd is None:
                send_json(connection, response)
            else:
                send_json_with_fd(connection, response, workspace_fd)
        except (OSError, ConnectionError, ValueError) as exc:
            if os.environ.get("NEXBRIDGE_E2E_DIAGNOSTICS") == "1":
                try:
                    fallback = self._error_response(request_id, "descriptor_transfer_failed")
                    fallback["diagnostic"] = str(exc)
                    send_json(connection, fallback)
                except (OSError, ConnectionError, ValueError):
                    pass
            return
        finally:
            if workspace_fd is not None:
                os.close(workspace_fd)

    def _bind(self) -> socket.socket:
        if self.socket_path.exists() or self.socket_path.is_symlink():
            raise FileExistsError("Project Store socket path already exists; stale sockets require explicit inspection.")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        bound_identity: tuple[int, int] | None = None
        try:
            server.bind(str(self.socket_path))
            bound_info = self.socket_path.lstat()
            if not stat.S_ISSOCK(bound_info.st_mode):
                raise PermissionError("Project Store bind path is not a Unix socket.")
            bound_identity = (bound_info.st_dev, bound_info.st_ino)
            os.chown(self.socket_path, -1, self.socket_gid, follow_symlinks=False)
            os.chmod(self.socket_path, 0o660, follow_symlinks=False)
            info = self.socket_path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid() or info.st_gid != self.socket_gid:
                raise PermissionError("Project Store socket ownership could not be verified.")
            self._bound_identity = (info.st_dev, info.st_ino)
            server.listen(16)
            server.settimeout(0.25)
            return server
        except Exception:
            server.close()
            try:
                current = self.socket_path.lstat()
                if (
                    bound_identity is not None
                    and stat.S_ISSOCK(current.st_mode)
                    and (current.st_dev, current.st_ino) == bound_identity
                ):
                    self.socket_path.unlink()
            except FileNotFoundError:
                pass
            raise

    def _cleanup_socket(self) -> None:
        identity = self._bound_identity
        if identity is None:
            return
        try:
            info = self.socket_path.lstat()
            if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == identity:
                self.socket_path.unlink()
        except FileNotFoundError:
            pass
        finally:
            self._bound_identity = None

    def wait_until_ready(self, timeout: float) -> bool:
        return self._ready.wait(timeout)

    def serve_forever(self) -> None:
        if self._server is not None:
            raise RuntimeError("Project Store server is already running.")
        self._stop.clear()
        server = self._bind()
        self._server = server
        self._ready.set()
        try:
            while not self._stop.is_set():
                try:
                    connection, _ = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self._stop.is_set():
                        break
                    raise
                with connection:
                    connection.settimeout(_MAX_CLIENT_SECONDS)
                    self.handle_connection(connection)
        finally:
            self._server = None
            server.close()
            self._cleanup_socket()

    def stop(self) -> None:
        self._stop.set()
        server = self._server
        if server is not None:
            server.close()
