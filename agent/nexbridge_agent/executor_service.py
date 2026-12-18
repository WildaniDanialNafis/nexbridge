from __future__ import annotations

import asyncio
import os
import re
import signal
import socket
import stat
import subprocess
import threading
from pathlib import Path
from typing import Any

from .approval_protocol import ApprovalRequest, Ed25519GrantAuthority, HMACGrantAuthority, ONE_SHOT_OPERATIONS, SignedApprovalGrant
from .executor_process_control import ExecutorProcessController
from .unix_ipc import peer_credentials, receive_json, send_json

_MAX_OUTPUT_BYTES = 48 * 1024
_MAX_TIMEOUT_SECONDS = 120
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _request_from_payload(payload: dict[str, Any], granted_root: Path) -> ApprovalRequest:
    required = {"request_id", "project_path", "operation", "argv", "cwd"}
    if set(payload) != required:
        raise ValueError("Skema permintaan executor tidak valid.")
    if not isinstance(payload["argv"], list):
        raise ValueError("Argumen executor tidak valid.")
    return ApprovalRequest.create(
        request_id=payload["request_id"],
        project_path=Path(payload["project_path"]),
        granted_root=granted_root,
        operation=payload["operation"],
        argv=payload["argv"],
        working_directory=Path(payload["cwd"]),
    )


class ExecutorRequestHandler:
    """Broker-only execution endpoint. The Agent must never connect to this socket."""

    def __init__(
        self,
        *,
        granted_root: Path,
        broker_uid: int,
        authority: HMACGrantAuthority | Ed25519GrantAuthority,
        process_controller: ExecutorProcessController | None = None,
        timeout_seconds: int = _MAX_TIMEOUT_SECONDS,
    ) -> None:
        if type(broker_uid) is not int or broker_uid < 0:
            raise ValueError("Broker UID tidak valid.")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= _MAX_TIMEOUT_SECONDS:
            raise ValueError("Batas waktu executor tidak valid.")
        root_input = Path(granted_root)
        if root_input.is_symlink():
            raise ValueError("Executor grant root must not be a symlink.")
        resolved_root = root_input.resolve(strict=True)
        if not resolved_root.is_dir():
            raise ValueError("Executor grant root must be a directory.")
        if process_controller is not None:
            if process_controller.authority is not authority:
                raise ValueError("Executor handler and process controller must share one grant authority.")
            if process_controller.granted_root != resolved_root:
                raise ValueError("Executor handler and process controller must share one grant root.")
        self.granted_root = resolved_root
        self.broker_uid = broker_uid
        self.authority = authority
        self.process_controller = process_controller
        self.timeout_seconds = timeout_seconds
        self._lock = threading.Lock()

    def _handle_process_rpc(self, envelope: dict[str, Any]) -> dict[str, Any]:
        if self.process_controller is None:
            raise PermissionError("Executor process lifecycle RPC is not configured.")
        rpc = envelope.get("rpc")
        if not isinstance(rpc, dict) or not isinstance(rpc.get("action"), str):
            raise ValueError("Executor process RPC tidak valid.")
        action = rpc["action"]

        if action == "start":
            if set(envelope) != {"rpc", "grant"}:
                raise ValueError("Process start wajib membawa tepat satu grant.")
            required = {"action", "request_id", "project_path", "operation", "argv", "cwd"}
            if set(rpc) != required or rpc["operation"] != "package_script":
                raise ValueError("Skema process start tidak valid.")
            token = envelope["grant"]
            if not isinstance(token, str):
                raise ValueError("Grant process start tidak valid.")
            request_payload = {key: rpc[key] for key in required if key != "action"}
            request = _request_from_payload(request_payload, self.granted_root)
            result = self.process_controller.start(
                project_path=request.project_path,
                argv=rpc["argv"],
                request=request,
                grant=SignedApprovalGrant(token),
            )
            return {"ok": True, "action": action, "request_id": request.request_id, **result}

        if action == "stop":
            if set(envelope) != {"rpc", "grant"}:
                raise ValueError("Process stop wajib membawa tepat satu grant.")
            required = {
                "action", "request_id", "project_path", "operation",
                "process_id", "argv", "cwd",
            }
            if set(rpc) != required or rpc["operation"] != "stop_process":
                raise ValueError("Skema process stop tidak valid.")
            process_id = rpc["process_id"]
            expected_argv = ["nexbridge-process-stop", process_id]
            if rpc["argv"] != expected_argv:
                raise PermissionError("Stop grant harus terikat ke process ID yang diminta.")
            token = envelope["grant"]
            if not isinstance(token, str):
                raise ValueError("Grant process stop tidak valid.")
            request_payload = {
                "request_id": rpc["request_id"],
                "project_path": rpc["project_path"],
                "operation": rpc["operation"],
                "argv": rpc["argv"],
                "cwd": rpc["cwd"],
            }
            request = _request_from_payload(request_payload, self.granted_root)
            result = self.process_controller.stop(
                project_path=request.project_path,
                process_id=process_id,
                request=request,
                grant=SignedApprovalGrant(token),
            )
            return {"ok": True, "action": action, "request_id": request.request_id, **result}

        if action == "read":
            if set(envelope) != {"rpc"}:
                raise ValueError("Process read tidak menerima grant atau field tambahan.")
            required = {"action", "request_id", "project_path", "process_id", "after_sequence"}
            if set(rpc) != required:
                raise ValueError("Skema process read tidak valid.")
            if not isinstance(rpc["request_id"], str) or not _REQUEST_ID.fullmatch(rpc["request_id"]):
                raise ValueError("Request ID process read tidak valid.")
            result = self.process_controller.read(
                project_path=rpc["project_path"],
                process_id=rpc["process_id"],
                after_sequence=rpc["after_sequence"],
            )
            return {"ok": True, "action": action, "request_id": rpc["request_id"], **result}

        if action == "list":
            if set(envelope) != {"rpc"}:
                raise ValueError("Process list tidak menerima grant atau field tambahan.")
            required = {"action", "request_id", "project_path"}
            if set(rpc) != required:
                raise ValueError("Skema process list tidak valid.")
            if not isinstance(rpc["request_id"], str) or not _REQUEST_ID.fullmatch(rpc["request_id"]):
                raise ValueError("Request ID process list tidak valid.")
            processes = self.process_controller.list(project_path=rpc["project_path"])
            return {
                "ok": True,
                "action": action,
                "request_id": rpc["request_id"],
                "processes": processes,
            }

        raise ValueError("Executor process RPC action tidak dikenal.")

    def handle(self, connection: socket.socket) -> dict[str, Any]:
        peer = peer_credentials(connection)
        if peer.uid != self.broker_uid:
            raise PermissionError("Hanya owner broker yang boleh meminta eksekusi.")
        envelope = receive_json(connection)
        if set(envelope) == {"hello"} and envelope["hello"] is True:
            return {"ok": True, "executor_instance_id": self.authority.executor_instance_id}
        if set(envelope) == {"rpc"} or set(envelope) == {"rpc", "grant"}:
            return self._handle_process_rpc(envelope)
        if set(envelope) != {"request", "grant"}:
            raise ValueError("Envelope executor tidak valid.")
        request_payload = envelope["request"]
        token = envelope["grant"]
        if not isinstance(request_payload, dict) or not isinstance(token, str):
            raise ValueError("Grant atau request executor tidak valid.")
        request = _request_from_payload(request_payload, self.granted_root)
        if request.operation not in ONE_SHOT_OPERATIONS:
            raise PermissionError("Operation requires the dedicated process lifecycle RPC.")
        if not self.authority.consume(SignedApprovalGrant(token), request):
            raise PermissionError("Grant tidak valid, kedaluwarsa, atau sudah digunakan.")

        if self.process_controller is None:
            raise PermissionError("One-shot execution requires the configured Landlock process controller.")
        project = Path(request.project_path)
        argv = request_payload["argv"]
        snapshot_path, launcher_argv, launcher_cwd = self.process_controller.prepare_one_shot(
            project_path=request.project_path,
            argv=argv,
        )
        environment = {
            "PATH": os.defpath,
            "HOME": str(project),
            "TMPDIR": str(project),
            "TMP": str(project),
            "TEMP": str(project),
            "XDG_CACHE_HOME": str(project / ".nexbridge-cache"),
            "npm_config_cache": str(project / ".nexbridge-cache" / "npm"),
            "LANG": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "4",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": "/dev/null",
            "GIT_CONFIG_KEY_1": "core.fsmonitor",
            "GIT_CONFIG_VALUE_1": "false",
            "GIT_CONFIG_KEY_2": "credential.helper",
            "GIT_CONFIG_VALUE_2": "",
            "GIT_CONFIG_KEY_3": "diff.external",
            "GIT_CONFIG_VALUE_3": "",
            "PYTHONNOUSERSITE": "1",
        }
        output = bytearray()
        output_truncated = [False]
        timed_out = False
        exit_code = 126
        try:
            with self._lock:
                process = subprocess.Popen(
                    launcher_argv,
                    cwd=launcher_cwd,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    close_fds=True,
                    start_new_session=True,
                    bufsize=0,
                )
                stream = process.stdout
                if stream is None:
                    raise RuntimeError("Executor output pipe was not created.")

                def drain_output() -> None:
                    while True:
                        chunk = stream.read(4096)
                        if not chunk:
                            break
                        remaining = _MAX_OUTPUT_BYTES - len(output)
                        if remaining > 0:
                            output.extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            output_truncated[0] = True
                    stream.close()

                reader = threading.Thread(
                    target=drain_output,
                    daemon=True,
                    name=f"nexbridge-one-shot-output-{process.pid}",
                )
                reader.start()
                try:
                    exit_code = process.wait(timeout=self.timeout_seconds)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    exit_code = process.wait()
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                reader.join(timeout=5)
                if reader.is_alive():
                    raise RuntimeError("Executor output stream did not close after process-group termination.")
        finally:
            try:
                snapshot_path.rmdir()
            except FileNotFoundError:
                pass
        output_text = bytes(output).decode("utf-8", errors="replace")
        if output_truncated[0]:
            output_text += "\\n… [output truncated at 48 KiB]"
        return {
            "ok": not timed_out and exit_code == 0,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "output": output_text,
            "request_id": request.request_id,
            "project": project.name,
        }

    def shutdown(self) -> None:
        if self.process_controller is not None:
            self.process_controller.shutdown()


class ExecutorUnixServer:
    """AF_UNIX server with private socket lifecycle and exact peer UID checks."""

    def __init__(
        self,
        *,
        socket_path: Path,
        handler: ExecutorRequestHandler,
        socket_mode: int = 0o600,
        socket_gid: int | None = None,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.handler = handler
        self._abstract = str(self.socket_path).startswith("@")
        if self._abstract and (socket_mode != 0o600 or socket_gid is not None):
            raise ValueError("Abstract socket tidak menerima mode file atau group.")
        if socket_mode not in {0o600, 0o660}:
            raise ValueError("Socket executor hanya boleh bermode 0600 atau 0660.")
        if socket_mode == 0o660 and (type(socket_gid) is not int or socket_gid < 0):
            raise ValueError("Socket 0660 wajib memiliki group broker yang eksplisit.")
        if socket_mode == 0o600 and socket_gid is not None:
            raise ValueError("Socket 0600 tidak menerima konfigurasi group.")
        self.socket_mode = socket_mode
        self.socket_gid = socket_gid
        self._server: socket.socket | None = None
        self._stop = threading.Event()

    def bind(self) -> socket.socket:
        if self._abstract:
            address = str(self.socket_path)[1:]
            if not address.startswith("nexbridge-") or len(address) > 100 or not address.replace("-", "").replace("_", "").replace(".", "").isalnum():
                raise ValueError("Nama abstract socket tidak valid.")
            bind_address = "\0" + address
        else:
            parent = self.socket_path.parent
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent_stat = parent.lstat()
            if not stat.S_ISDIR(parent_stat.st_mode) or parent.is_symlink():
                raise RuntimeError("Direktori socket harus direktori reguler, bukan symlink.")
            parent_mode = stat.S_IMODE(parent_stat.st_mode)
            if parent_stat.st_uid != os.geteuid() or parent_mode & 0o007:
                raise PermissionError("Direktori socket harus dimiliki executor dan tidak boleh world-accessible.")
            if self.socket_mode == 0o600 and parent_mode & 0o070:
                raise PermissionError("Direktori socket 0600 harus privat untuk executor.")
            if self.socket_mode == 0o660 and (
                parent_stat.st_gid != self.socket_gid
                or parent_mode & 0o050 != 0o050
                or parent_mode & 0o020
            ):
                raise PermissionError("Direktori socket 0660 harus dapat ditelusuri group broker tanpa group-write.")
            if self.socket_path.exists() or self.socket_path.is_symlink():
                raise FileExistsError("Path socket sudah ada; tidak akan menghapus file/socket secara otomatis.")
            bind_address = str(self.socket_path)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(bind_address)
            if not self._abstract and self.socket_gid is not None:
                os.chown(self.socket_path, -1, self.socket_gid, follow_symlinks=False)
            if not self._abstract:
                os.chmod(self.socket_path, self.socket_mode, follow_symlinks=False)
            server.listen(16)
            server.settimeout(0.5)
        except Exception:
            server.close()
            if not self._abstract:
                try:
                    info = self.socket_path.lstat()
                    if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                        self.socket_path.unlink()
                except FileNotFoundError:
                    pass
            raise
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
                        result = self.handler.handle(connection)
                        send_json(connection, result)
                    except Exception as exc:
                        try:
                            send_json(connection, {"ok": False, "error": type(exc).__name__})
                        except (OSError, ValueError):
                            pass
        finally:
            server.close()
            self._server = None
            self.handler.shutdown()
            if not self._abstract:
                try:
                    info = self.socket_path.lstat()
                    if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                        self.socket_path.unlink()
                except FileNotFoundError:
                    pass

    def stop(self) -> None:
        self._stop.set()


async def execute_approved_request(
    *,
    socket_path: Path,
    executor_uid: int,
    request: ApprovalRequest,
    argv: list[str],
    grant: SignedApprovalGrant,
) -> dict[str, Any]:
    """Broker-side transport. Never return or log the grant token to the Agent."""
    if request.operation not in ONE_SHOT_OPERATIONS:
        raise ValueError("Operation requires the dedicated process lifecycle RPC.")
    if not isinstance(grant, SignedApprovalGrant) or not grant.token:
        raise ValueError("Signed grant broker tidak valid.")
    return await asyncio.to_thread(
        _execute_approved_sync,
        socket_path,
        executor_uid,
        request,
        argv,
        grant,
    )


def _execute_approved_sync(
    socket_path: Path,
    executor_uid: int,
    request: ApprovalRequest,
    argv: list[str],
    grant: SignedApprovalGrant,
) -> dict[str, Any]:
    from .approval_protocol import command_digest
    if command_digest(argv, Path(request.project_path), operation=request.operation) != request.command_sha256:
        raise PermissionError("Argumen berubah setelah persetujuan owner.")
    request_payload = {
        "request_id": request.request_id,
        "project_path": request.project_path,
        "operation": request.operation,
        "argv": argv,
        "cwd": request.project_path,
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(130)
        address = str(socket_path)
        connection.connect("\0" + address[1:] if address.startswith("@") else address)
        peer = peer_credentials(connection)
        if peer.uid != executor_uid:
            raise PermissionError("Socket tujuan bukan executor dengan UID yang diharapkan.")
        send_json(connection, {"request": request_payload, "grant": grant.token})
        return receive_json(connection)


async def execute_process_rpc(
    *,
    socket_path: Path,
    executor_uid: int,
    rpc: dict[str, Any],
    grant: SignedApprovalGrant | None = None,
) -> dict[str, Any]:
    if not isinstance(rpc, dict) or rpc.get("action") not in {"start", "read", "list", "stop"}:
        raise ValueError("Executor process RPC action tidak valid.")
    requires_grant = rpc["action"] in {"start", "stop"}
    if requires_grant != isinstance(grant, SignedApprovalGrant):
        raise ValueError("Signed grant hanya wajib untuk process start/stop.")
    if grant is not None and not grant.token:
        raise ValueError("Signed grant process RPC kosong.")
    return await asyncio.to_thread(
        _execute_process_rpc_sync,
        socket_path,
        executor_uid,
        rpc,
        grant,
    )


def _execute_process_rpc_sync(
    socket_path: Path,
    executor_uid: int,
    rpc: dict[str, Any],
    grant: SignedApprovalGrant | None,
) -> dict[str, Any]:
    if type(executor_uid) is not int or executor_uid < 0:
        raise ValueError("Executor UID tidak valid.")
    envelope: dict[str, Any] = {"rpc": rpc}
    if grant is not None:
        envelope["grant"] = grant.token
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(10)
        address = str(socket_path)
        connection.connect("\0" + address[1:] if address.startswith("@") else address)
        peer = peer_credentials(connection)
        if peer.uid != executor_uid:
            raise PermissionError("Socket tujuan bukan executor dengan UID yang diharapkan.")
        send_json(connection, envelope)
        return receive_json(connection)
