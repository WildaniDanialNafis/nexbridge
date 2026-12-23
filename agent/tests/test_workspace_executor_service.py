from __future__ import annotations

import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexbridge_agent.approval_protocol import Ed25519GrantVerifier, WorkspaceApprovalRequest
from nexbridge_agent.project_store_client import BoundWorkspace
from nexbridge_agent.executor_service import ExecutorUnixServer
from nexbridge_agent.unix_ipc import receive_json, send_json
from nexbridge_agent.workspace_executor_service import WorkspaceExecutorRequestHandler


class _PackageController:
    def __init__(self, authority: Ed25519GrantVerifier) -> None:
        self.executor_uid = 1002
        self.authority = authority
        self.received: dict[str, object] | None = None

    def start(self, **kwargs):
        self.received = {"method": "start", **kwargs}
        return {"ok": True, "process_id": "process-opaque-id"}

    def read_process(self, **kwargs):
        self.received = {"method": "read", **kwargs}
        return {"process_id": kwargs["process_id"], "status": "running", "lines": []}

    def list_processes(self, **kwargs):
        self.received = {"method": "list", **kwargs}
        return []

    def stop_process(self, **kwargs):
        self.received = {"method": "stop", **kwargs}
        return {"process_id": kwargs["process_id"], "status": "stopped"}

    def shutdown(self) -> None:
        pass


class WorkspaceExecutorRequestHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.authority = Ed25519GrantVerifier(bytes(32), "executor-instance-" + "a" * 32)
        self.controller = _PackageController(self.authority)
        self.handler = WorkspaceExecutorRequestHandler(
            broker_uid=1001,
            executor_uid=1002,
            authority=self.authority,
            package_controller=self.controller,  # type: ignore[arg-type]
        )
        self.rpc = {
            "action": "start",
            "request_id": "request-001",
            "operation": "package_script",
            "argv": ["/usr/bin/npm", "run", "build"],
            "workspace_id": "workspace_opaque_001",
            "project_id": "demo",
            "snapshot_id": "snapshot_opaque_001",
            "snapshot_digest": "a" * 64,
            "source_generation": "b" * 64,
            "executor_uid": 1002,
            "package_manifest_sha256": "c" * 64,
        }

    def _handle(self, *, peer_uid: int = 1001, rpc: dict | None = None, with_grant: bool = True):
        envelope = {"rpc": self.rpc if rpc is None else rpc}
        if with_grant:
            envelope["grant"] = "signed-token"
        with (
            patch("nexbridge_agent.workspace_executor_service.peer_credentials", return_value=SimpleNamespace(uid=peer_uid)),
            patch("nexbridge_agent.workspace_executor_service.receive_json", return_value=envelope),
        ):
            return self.handler.handle(object())  # type: ignore[arg-type]

    def _workspace_rpc(self, action: str) -> dict:
        return {
            "action": action, "request_id": "request-002",
            "workspace_id": self.rpc["workspace_id"], "project_id": self.rpc["project_id"],
            "snapshot_id": self.rpc["snapshot_id"], "snapshot_digest": self.rpc["snapshot_digest"],
            "source_generation": self.rpc["source_generation"], "executor_uid": self.rpc["executor_uid"],
        }

    def test_accepts_path_free_workspace_start_and_passes_bound_identity(self) -> None:
        result = self._handle()
        self.assertTrue(result["ok"])
        assert self.controller.received is not None
        workspace = self.controller.received["workspace"]
        self.assertIsInstance(workspace, BoundWorkspace)
        self.assertEqual(workspace.workspace_id, self.rpc["workspace_id"])
        self.assertEqual(workspace.executor_uid, 1002)
        self.assertEqual(self.controller.received["argv"], self.rpc["argv"])

    def test_rejects_legacy_project_path_or_cwd_fields(self) -> None:
        rpc = dict(self.rpc, project_path="/home/owner/project", cwd="/home/owner/project")
        with self.assertRaises(ValueError):
            self._handle(rpc=rpc)
        self.assertIsNone(self.controller.received)

    def test_rejects_non_broker_peer(self) -> None:
        with self.assertRaises(PermissionError):
            self._handle(peer_uid=1003)
        self.assertIsNone(self.controller.received)

    def test_rejects_workspace_bound_to_another_executor_uid(self) -> None:
        rpc = dict(self.rpc, executor_uid=1003)
        with self.assertRaises(PermissionError):
            self._handle(rpc=rpc)
        self.assertIsNone(self.controller.received)

    def test_accepts_workspace_read_without_a_grant(self) -> None:
        rpc = self._workspace_rpc("read")
        rpc.update({"process_id": "process_1234567890123456", "after_sequence": 7})
        result = self._handle(rpc=rpc, with_grant=False)
        self.assertTrue(result["ok"])
        self.assertEqual(self.controller.received["method"], "read")
        self.assertEqual(self.controller.received["after_sequence"], 7)

    def test_accepts_workspace_list_without_a_grant(self) -> None:
        result = self._handle(rpc=self._workspace_rpc("list"), with_grant=False)
        self.assertTrue(result["ok"])
        self.assertEqual(self.controller.received["method"], "list")

    def test_accepts_workspace_stop_with_signed_grant(self) -> None:
        rpc = self._workspace_rpc("stop")
        rpc.update({"operation": "stop_process", "process_id": "process_1234567890123456"})
        result = self._handle(rpc=rpc)
        self.assertTrue(result["ok"])
        self.assertEqual(self.controller.received["method"], "stop")
        request = self.controller.received["request"]
        expected = WorkspaceApprovalRequest.create_process_stop(
            request_id=rpc["request_id"],
            project_id=rpc["project_id"],
            snapshot_id=rpc["snapshot_id"],
            snapshot_digest=rpc["snapshot_digest"],
            source_generation=rpc["source_generation"],
            workspace_id=rpc["workspace_id"],
            process_id=rpc["process_id"],
        )
        self.assertEqual(request.operation, "stop_process")
        self.assertEqual(request.workspace_id, rpc["workspace_id"])
        self.assertEqual(request.command_sha256, expected.command_sha256)

    def test_rejects_workspace_read_with_grant(self) -> None:
        rpc = self._workspace_rpc("read")
        rpc.update({"process_id": "process_1234567890123456", "after_sequence": 0})
        with self.assertRaises(ValueError):
            self._handle(rpc=rpc, with_grant=True)
        self.assertIsNone(self.controller.received)

    def test_rejects_workspace_stop_without_grant(self) -> None:
        rpc = self._workspace_rpc("stop")
        rpc.update({"operation": "stop_process", "process_id": "process_1234567890123456"})
        with self.assertRaises(ValueError):
            self._handle(rpc=rpc, with_grant=False)
        self.assertIsNone(self.controller.received)

    def test_rejects_invalid_workspace_process_id(self) -> None:
        rpc = self._workspace_rpc("read")
        rpc.update({"process_id": "../escape", "after_sequence": 0})
        with self.assertRaises(ValueError):
            self._handle(rpc=rpc, with_grant=False)
        self.assertIsNone(self.controller.received)


    def test_rejects_unknown_missing_and_mistyped_workspace_rpc_fields(self) -> None:
        invalid_requests = []
        unknown = dict(self.rpc, unexpected_field="must-be-rejected")
        invalid_requests.append(unknown)
        missing = dict(self.rpc)
        missing.pop("package_manifest_sha256")
        invalid_requests.append(missing)
        mistyped_uid = dict(self.rpc, executor_uid="1002")
        invalid_requests.append(mistyped_uid)
        mistyped_argv = dict(self.rpc, argv="/usr/bin/npm run build")
        invalid_requests.append(mistyped_argv)
        mistyped_digest = dict(self.rpc, snapshot_digest=123)
        invalid_requests.append(mistyped_digest)

        for rpc in invalid_requests:
            with self.subTest(rpc=rpc):
                with self.assertRaises((ValueError, PermissionError)):
                    self._handle(rpc=rpc)
                self.assertIsNone(self.controller.received)


    def test_real_unix_socket_rejects_kernel_peer_with_unconfigured_uid(self) -> None:
        self.handler = WorkspaceExecutorRequestHandler(
            broker_uid=os.getuid() + 1,
            executor_uid=1002,
            authority=self.authority,
            package_controller=self.controller,  # type: ignore[arg-type]
        )
        response = self._round_trip_through_unix_server({
            "rpc": dict(self.rpc),
            "grant": "signed-token",
        })
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"], "PermissionError")
        self.assertIsNone(self.controller.received)


    def _round_trip_through_unix_server(self, envelope: dict) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            socket_path = Path(directory) / "executor.sock"
            server = ExecutorUnixServer(socket_path=socket_path, handler=self.handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 3
                connection = None
                while time.monotonic() < deadline:
                    candidate = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    candidate.settimeout(2)
                    try:
                        candidate.connect(str(socket_path))
                        connection = candidate
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        candidate.close()
                        time.sleep(0.01)
                self.assertIsNotNone(connection, "Executor Unix socket did not become connectable.")
                assert connection is not None
                with connection:
                    send_json(connection, envelope)
                    return receive_json(connection)
            finally:
                server.stop()
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive(), "Executor Unix server did not stop.")

    def test_real_unix_socket_dispatches_path_free_workspace_request(self) -> None:
        self.handler = WorkspaceExecutorRequestHandler(
            broker_uid=os.getuid(),
            executor_uid=1002,
            authority=self.authority,
            package_controller=self.controller,  # type: ignore[arg-type]
        )
        response = self._round_trip_through_unix_server({
            "rpc": dict(self.rpc),
            "grant": "signed-token",
        })
        self.assertTrue(response["ok"])
        self.assertEqual(response["process_id"], "process-opaque-id")
        self.assertEqual(self.controller.received["method"], "start")

    def test_real_unix_socket_fails_closed_on_legacy_path_fields(self) -> None:
        self.handler = WorkspaceExecutorRequestHandler(
            broker_uid=os.getuid(),
            executor_uid=1002,
            authority=self.authority,
            package_controller=self.controller,  # type: ignore[arg-type]
        )
        rpc = dict(self.rpc, project_path="/owner/source", cwd="/owner/source")
        response = self._round_trip_through_unix_server({
            "rpc": rpc,
            "grant": "signed-token",
        })
        self.assertEqual(response, {
            "ok": False,
            "error": "ValueError",
            "diagnostic": "Path-free workspace process RPC schema is invalid.",
        })
        self.assertIsNone(self.controller.received)


if __name__ == "__main__":
    unittest.main()
