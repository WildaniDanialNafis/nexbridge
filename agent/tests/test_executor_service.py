import os
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexbridge_agent.approval_protocol import ApprovalRequest, Ed25519GrantAuthority, HMACGrantAuthority
from nexbridge_agent.executor_process_control import ExecutorProcessController
from nexbridge_agent.executor_service import ExecutorRequestHandler, ExecutorUnixServer
from nexbridge_agent.unix_ipc import receive_json, send_json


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
        self.snapshot_store = self.root / "snapshots"
        self.workspace_store = self.root / "workspaces"
        self.snapshot_store.mkdir(mode=0o700)
        self.workspace_store.mkdir(mode=0o700)
        self.authority = HMACGrantAuthority(b"x" * 32, "executor-test-instance")
        self.process_controller = ExecutorProcessController(
            granted_root=self.root,
            granted_projects={"demo"},
            authority=self.authority,
            snapshot_store=self.snapshot_store,
            workspace_store=self.workspace_store,
        )
        self.handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
            process_controller=self.process_controller,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_executor_service_wires_production_ed25519_verifier(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        private_key = Ed25519PrivateKey.generate()
        authority = Ed25519GrantAuthority(
            executor_instance_id="executor-production-test",
            public_key=private_key.public_key(),
        )
        snapshot_store = self.snapshot_store
        workspace_store = self.workspace_store
        controller = ExecutorProcessController(
            granted_root=self.root,
            granted_projects={"demo"},
            authority=authority,
            snapshot_store=snapshot_store,
            workspace_store=workspace_store,
        )
        handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=authority,
            process_controller=controller,
        )
        self.assertIs(handler.process_controller, controller)
        self.assertIs(handler.process_controller.authority, authority)

    def test_executor_instance_handshake_requires_broker_peer_and_returns_fresh_id(self):
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with patch(
                "nexbridge_agent.executor_service.peer_credentials",
                return_value=SimpleNamespace(uid=os.getuid()),
            ), patch(
                "nexbridge_agent.executor_service.receive_json",
                return_value={"hello": True},
            ):
                response = self.handler.handle(server)
            self.assertEqual(
                response,
                {"ok": True, "executor_instance_id": "executor-test-instance"},
            )
        finally:
            client.close()
            server.close()

        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with patch(
                "nexbridge_agent.executor_service.peer_credentials",
                return_value=SimpleNamespace(uid=os.getuid() + 1),
            ):
                with self.assertRaises(PermissionError):
                    self.handler.handle(server)
        finally:
            client.close()
            server.close()

    def invoke(self, grant, *, request=None, argv=None):
        request = request or self.request
        argv = argv or self.argv
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {
                "request": {
                    "request_id": request.request_id,
                    "project_path": request.project_path,
                    "operation": request.operation,
                    "argv": argv,
                    "cwd": request.project_path,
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

    def test_one_shot_is_confined_to_the_selected_project(self):
        sibling = self.root / "other"
        sibling.mkdir()
        secret = sibling / "secret.txt"
        secret.write_text("sibling secret", encoding="utf-8")
        script = (
            "from pathlib import Path\\n"
            f"secret = Path({str(secret)!r})\\n"
            "try:\\n"
            " secret.read_text(encoding='utf-8')\\n"
            " print('sibling-readable')\\n"
            "except PermissionError:\\n"
            " print('sibling-denied')\\n"
            "Path('one-shot-output.txt').write_text('project-write-ok', encoding='utf-8')\\n"
        )
        argv = ["/usr/bin/python3", "-c", script]
        request = ApprovalRequest.create(
            request_id="executor-one-shot-isolation",
            project_path=self.project,
            granted_root=self.root,
            operation="command_console",
            argv=argv,
            working_directory=self.project,
        )
        grant = self.authority.issue(request)
        result = self.invoke(grant.token, request=request, argv=argv)
        self.assertTrue(result["ok"], msg=result["output"])
        self.assertIn("sibling-denied", result["output"])
        self.assertNotIn("sibling-readable", result["output"])
        self.assertEqual(
            (self.project / "one-shot-output.txt").read_text(encoding="utf-8"),
            "project-write-ok",
        )
        self.assertEqual(list(self.snapshot_store.iterdir()), [])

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
        )
        grant = self.authority.issue(request)
        package_file.write_text('{"scripts":{"test":"changed"}}')
        payload = {
            "request_id": request.request_id,
            "project_path": request.project_path,
            "operation": request.operation,
            "argv": ["/usr/bin/npm", "run", "test"],
            "cwd": request.project_path,
        }
        snapshot_store = self.root / "snapshots"
        workspace_store = self.root / "workspaces"
        snapshot_store.mkdir(mode=0o700)
        workspace_store.mkdir(mode=0o700)
        controller = ExecutorProcessController(
            granted_root=self.root,
            granted_projects={"demo"},
            authority=self.authority,
            snapshot_store=snapshot_store,
            workspace_store=workspace_store,
        )
        handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
            process_controller=controller,
        )
        rpc = {
            "action": "start",
            "request_id": request.request_id,
            "project_path": request.project_path,
            "operation": request.operation,
            "argv": ["/usr/bin/npm", "run", "test"],
            "cwd": request.project_path,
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

    def test_rejects_lifecycle_operation_on_one_shot_envelope(self):
        request = ApprovalRequest.create(
            request_id="one-shot-package-script",
            project_path=self.project,
            granted_root=self.root,
            operation="package_script",
            argv=["/usr/bin/npm", "run", "test"],
            working_directory=self.project,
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


if __name__ == "__main__":
    unittest.main()
