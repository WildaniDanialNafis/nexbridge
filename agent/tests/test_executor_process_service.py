import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority
from nexbridge_agent.executor_process_service import ExecutorProcessRequestHandler
from nexbridge_agent.executor_processes import ExecutorProcessTable
from nexbridge_agent.executor_service import ExecutorUnixServer
from nexbridge_agent.executor_process_service import forward_process_request
from nexbridge_agent.unix_ipc import receive_json, send_json


class ExecutorProcessRequestHandlerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}")
        self.authority = HMACGrantAuthority(b"p" * 32, "process-service-test")
        self.table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10)
        self.handler = ExecutorProcessRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
        )
        self.handler.controller.process_table = self.table

    def tearDown(self):
        self.handler.shutdown()
        self.temp.cleanup()

    def request(self, operation, argv, request_id):
        return ApprovalRequest.create(
            request_id=request_id,
            project_path=self.project,
            granted_root=self.root,
            operation=operation,
            argv=argv,
            working_directory=self.project,
        )

    def invoke(self, envelope, *, broker_uid=None):
        handler = self.handler
        if broker_uid is not None:
            handler = ExecutorProcessRequestHandler(
                granted_root=self.root,
                broker_uid=broker_uid,
                authority=self.authority,
                controller=self.handler.controller,
            )
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, envelope)
            result = handler.handle(server)
            send_json(server, result)
            return receive_json(client)
        finally:
            client.close()
            server.close()

    def test_start_read_and_stop_use_executor_owned_table(self):
        argv = [sys.executable, "-c", "import time; print('executor-owned', flush=True); time.sleep(10)"]
        approval = self.request("command_console", argv, "process-start-1")
        grant = self.authority.issue(approval)
        started = self.invoke({
            "action": "start",
            "request": {
                "request_id": approval.request_id,
                "project_path": approval.project_path,
                "operation": approval.operation,
                "argv": argv,
                "cwd": approval.project_path,
            },
            "grant": grant.token,
        })
        self.assertTrue(started["ok"])
        process_id = started["process_id"]

        listed = self.invoke({"action": "list", "project_path": str(self.project)})
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["processes"][0]["process_id"], process_id)

        read = self.invoke({
            "action": "read",
            "project_path": str(self.project),
            "process_id": process_id,
            "after_sequence": 0,
        })
        self.assertTrue(read["ok"])
        self.assertEqual(read["process_id"], process_id)

        stop_argv = ["nexbridge-process-stop", process_id]
        stop_approval = self.request("stop_process", stop_argv, "process-stop-1")
        stop_grant = self.authority.issue(stop_approval)
        stopped = self.invoke({
            "action": "stop",
            "request": {
                "request_id": stop_approval.request_id,
                "project_path": stop_approval.project_path,
                "operation": stop_approval.operation,
                "argv": stop_argv,
                "cwd": stop_approval.project_path,
            },
            "grant": stop_grant.token,
            "process_id": process_id,
        })
        self.assertTrue(stopped["ok"])
        self.assertEqual(stopped["status"], "stopped")

    def test_start_rejects_missing_and_replayed_grants(self):
        argv = [sys.executable, "-c", "print('must-not-run')"]
        approval = self.request("package_script", argv, "process-grant-1")
        payload = {
            "request_id": approval.request_id,
            "project_path": approval.project_path,
            "operation": approval.operation,
            "argv": argv,
            "cwd": approval.project_path,
        }
        with self.assertRaises(PermissionError):
            self.invoke({"action": "start", "request": payload, "grant": ""})

        grant = self.authority.issue(approval)
        envelope = {"action": "start", "request": payload, "grant": grant.token}
        self.assertTrue(self.invoke(envelope)["ok"])
        with self.assertRaises(PermissionError):
            self.invoke(envelope)

    def test_broker_transport_checks_executor_peer_and_forwards_request(self):
        socket_name = f"@nexbridge-process-transport-{os.getpid()}"
        server = ExecutorUnixServer(
            socket_path=Path(socket_name),
            handler=self.handler,
        )
        server.bind()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = forward_process_request(
                socket_path=Path(socket_name),
                executor_uid=os.getuid(),
                envelope={"action": "list", "project_path": str(self.project)},
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["processes"], [])
        finally:
            server.stop()
            thread.join(timeout=2)

    def test_rejects_non_broker_peer(self):
        with self.assertRaises(PermissionError):
            self.invoke(
                {"action": "list", "project_path": str(self.project)},
                broker_uid=os.getuid() + 1,
            )

    def test_rejects_unknown_actions_and_unscoped_project(self):
        with self.assertRaises(ValueError):
            self.invoke({"action": "shutdown"})
        with self.assertRaises((ValueError, PermissionError)):
            self.invoke({
                "action": "list",
                "project_path": str(self.root.parent),
            })


if __name__ == "__main__":
    unittest.main()
