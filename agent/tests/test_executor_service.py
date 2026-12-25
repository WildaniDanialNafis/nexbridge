import os
import socket
import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority
from nexbridge_agent.executor_process_control import ExecutorProcessController
from nexbridge_agent.executor_service import ExecutorRequestHandler, ExecutorUnixServer, _request_from_payload
from nexbridge_agent.unix_ipc import receive_json, send_json


def _test_command_builder(argv, _project, _environment):
    """Explicit unconfined launcher for isolated unit tests only."""
    return argv


class ExecutorRequestHandlerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "grants"
        self.root.mkdir()
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "package.json").write_text('{"scripts":{"test":"unused"}}')
        self.argv = ["/usr/bin/python3", "-c", "print('executor-ok')"]
        self.request = ApprovalRequest.create(
            request_id="executor-test-1",
            project_path=self.project,
            granted_root=self.root,
            operation="command_console",
            argv=self.argv,
            working_directory=self.project,
        )
        self.authority = HMACGrantAuthority(b"x" * 32, "executor-test-instance")
        self.handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
            command_builder=_test_command_builder,
        )

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, grant):
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {
                "request": {
                    "request_id": self.request.request_id,
                    "project_path": self.request.project_path,
                    "operation": self.request.operation,
                    "argv": self.argv,
                    "cwd": self.request.project_path,
                },
                "grant": grant,
            })
            result = self.handler.handle(server)
            send_json(server, result)
            return receive_json(client)
        finally:
            client.close()
            server.close()

    def test_executes_only_with_valid_signed_grant(self):
        grant = self.authority.issue(self.request)
        result = self.invoke(grant.token)
        self.assertTrue(result["ok"])
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("executor-ok", result["output"])
        self.assertEqual(result["request_id"], "executor-test-1")

    def test_valid_grant_fails_closed_without_command_sandbox(self):
        handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
        )
        grant = self.authority.issue(self.request)
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {
                "request": {
                    "request_id": self.request.request_id,
                    "project_path": self.request.project_path,
                    "operation": self.request.operation,
                    "argv": self.argv,
                    "cwd": self.request.project_path,
                },
                "grant": grant.token,
            })
            with self.assertRaisesRegex(RuntimeError, "sandbox is not configured"):
                handler.handle(server)
        finally:
            client.close()
            server.close()

    def test_rejects_replayed_grant(self):
        grant = self.authority.issue(self.request)
        self.assertTrue(self.invoke(grant.token)["ok"])
        with self.assertRaises(PermissionError):
            self.invoke(grant.token)

    def test_rejects_wrong_peer_uid(self):
        handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid() + 1,
            authority=self.authority,
        )
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with self.assertRaises(PermissionError):
                handler.handle(server)
        finally:
            client.close()
            server.close()

    def test_rejects_package_manifest_changed_after_grant(self):
        package_file = self.project / "package.json"
        request = ApprovalRequest.create(
            request_id="manifest-change",
            project_path=self.project,
            granted_root=self.root,
            operation="package_script",
            argv=["/usr/bin/npm", "run", "test"],
            working_directory=self.project,
            snapshot_id="snapshot_identifier_manifest" ,
            snapshot_digest="a" * 64,
            source_generation="b" * 64,
        )
        grant = self.authority.issue(request)
        package_file.write_text('{"scripts":{"test":"changed"}}')
        payload = {
            "request_id": request.request_id,
            "project_path": request.project_path,
            "operation": request.operation,
            "argv": ["/usr/bin/npm", "run", "test"],
            "cwd": request.project_path,
            "project_id": request.project_id,
            "snapshot_id": request.snapshot_id,
            "snapshot_digest": request.snapshot_digest,
            "source_generation": request.source_generation,
        }
        controller = ExecutorProcessController(
            granted_root=self.root,
            granted_projects={"demo"},
            authority=self.authority,
            process_table=__import__("nexbridge_agent.executor_processes", fromlist=["ExecutorProcessTable"]).ExecutorProcessTable(
                command_builder=_test_command_builder
            ),
        )
        handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
            process_controller=controller,
            command_builder=_test_command_builder,
        )
        rpc = {
            "action": "start",
            "request_id": request.request_id,
            "project_path": request.project_path,
            "operation": request.operation,
            "argv": ["/usr/bin/npm", "run", "test"],
            "cwd": request.project_path,
            "project_id": request.project_id,
            "snapshot_id": request.snapshot_id,
            "snapshot_digest": request.snapshot_digest,
            "source_generation": request.source_generation,
        }
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {"rpc": rpc, "grant": grant.token})
            with self.assertRaises(PermissionError):
                handler.handle(server)
        finally:
            client.close()
            server.close()
            controller.shutdown()

    def test_rejects_mismatched_project_id_in_snapshot_rpc(self):
        request = ApprovalRequest.create(
            request_id="project-id-mismatch",
            project_path=self.project,
            granted_root=self.root,
            operation="package_script",
            argv=["/usr/bin/npm", "run", "test"],
            working_directory=self.project,
            snapshot_id="snapshot_identifier_project",
            snapshot_digest="a" * 64,
            source_generation="b" * 64,
        )
        payload = {
            "request_id": request.request_id,
            "project_path": request.project_path,
            "operation": request.operation,
            "argv": ["/usr/bin/npm", "run", "test"],
            "cwd": request.project_path,
            "project_id": "different-project",
            "snapshot_id": request.snapshot_id,
            "snapshot_digest": request.snapshot_digest,
            "source_generation": request.source_generation,
        }
        with self.assertRaisesRegex(PermissionError, "Project ID"):
            _request_from_payload(payload, self.root)

    def test_rejects_lifecycle_operation_on_one_shot_envelope(self):
        request = ApprovalRequest.create(
            request_id="one-shot-package-script",
            project_path=self.project,
            granted_root=self.root,
            operation="package_script",
            argv=["/usr/bin/npm", "run", "test"],
            working_directory=self.project,
            snapshot_id="snapshot_identifier_oneshot",
            snapshot_digest="c" * 64,
            source_generation="d" * 64,
        )
        grant = self.authority.issue(request)
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {
                "request": {
                    "request_id": request.request_id,
                    "project_path": request.project_path,
                    "operation": request.operation,
                    "argv": ["/usr/bin/npm", "run", "test"],
                    "cwd": request.project_path,
                    "project_id": request.project_id,
                    "snapshot_id": request.snapshot_id,
                    "snapshot_digest": request.snapshot_digest,
                    "source_generation": request.source_generation,
                },
                "grant": grant.token,
            })
            with self.assertRaises(PermissionError):
                self.handler.handle(server)
        finally:
            client.close()
            server.close()

    def test_rejects_argv_changed_after_grant(self):
        grant = self.authority.issue(self.request)
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {
                "request": {
                    "request_id": self.request.request_id,
                    "project_path": self.request.project_path,
                    "operation": self.request.operation,
                    "argv": ["/usr/bin/python3", "-c", "print('changed')"],
                    "cwd": self.request.project_path,
                },
                "grant": grant.token,
            })
            with self.assertRaises(PermissionError):
                self.handler.handle(server)
        finally:
            client.close()
            server.close()


class ExecutorUnixServerTest(unittest.TestCase):
    def test_binds_linux_abstract_socket_without_filesystem_path(self):
        root = Path(tempfile.mkdtemp())
        try:
            handler = ExecutorRequestHandler(
                granted_root=root,
                broker_uid=os.getuid(),
                authority=HMACGrantAuthority(b"a" * 32, "abstract-instance"),
            )
            name = Path(f"@nexbridge-executor-test-{os.getpid()}")
            server = ExecutorUnixServer(socket_path=name, handler=handler)
            listener = server.bind()
            try:
                self.assertTrue(listener.getsockname().startswith(b"\0nexbridge-"))
            finally:
                listener.close()
        finally:
            root.rmdir()

    def test_creates_group_access_socket_for_broker_uid_group(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "shared"
            directory.mkdir(mode=0o750)
            path = directory / "executor.sock"
            root = Path(temp) / "grants"
            root.mkdir()
            handler = ExecutorRequestHandler(
                granted_root=root,
                broker_uid=os.getuid(),
                authority=HMACGrantAuthority(b"z" * 32, "group-instance"),
            )
            server = ExecutorUnixServer(
                socket_path=path,
                handler=handler,
                socket_mode=0o660,
                socket_gid=os.getgid(),
            )
            listener = server.bind()
            try:
                self.assertEqual(path.stat().st_mode & 0o777, 0o660)
                self.assertEqual(path.stat().st_gid, os.getgid())
            finally:
                listener.close()
                path.unlink()

    def test_creates_private_socket_without_overwriting_existing_path(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "private"
            directory.mkdir(mode=0o700)
            path = directory / "executor.sock"
            root = Path(temp) / "grants"
            root.mkdir()
            handler = ExecutorRequestHandler(
                granted_root=root,
                broker_uid=os.getuid(),
                authority=HMACGrantAuthority(b"y" * 32, "instance"),
            )
            server = ExecutorUnixServer(socket_path=path, handler=handler)
            listener = server.bind()
            try:
                self.assertTrue(path.is_socket())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(FileExistsError):
                    ExecutorUnixServer(socket_path=path, handler=handler).bind()
            finally:
                listener.close()
                path.unlink()


    def test_socket_cleanup_runs_when_handler_shutdown_fails(self):
        class FailingHandler:
            def __init__(self):
                self.shutdown_calls = 0

            def shutdown(self):
                self.shutdown_calls += 1
                raise RuntimeError("simulated handler shutdown failure")

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "executor.sock"
            handler = FailingHandler()
            server = ExecutorUnixServer(socket_path=path, handler=handler)
            server.bind()
            server.stop()

            with self.assertRaisesRegex(RuntimeError, "simulated handler shutdown failure"):
                server.serve_forever()

            self.assertEqual(handler.shutdown_calls, 1)
            self.assertIsNone(server._server)
            self.assertFalse(path.exists())

if __name__ == "__main__":
    unittest.main()
