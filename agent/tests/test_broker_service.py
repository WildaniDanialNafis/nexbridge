import asyncio
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexbridge_agent.approval_protocol import HMACGrantAuthority
from nexbridge_agent.broker_service import (
    OwnerBrokerServer,
    request_execution,
    request_executor_instance_id,
    validate_executor_socket_metadata,
)
from nexbridge_agent.executor_service import ExecutorRequestHandler, ExecutorUnixServer


class AutoApprovePrompt:
    def __init__(self):
        self.calls = 0

    async def approve(self, *, project, operation, command, operator=None):
        self.calls += 1
        return True


class BrokerExecutorFlowTest(unittest.TestCase):
    def test_executor_socket_metadata_requires_private_directory_and_shared_group_socket(self):
        parent = SimpleNamespace(st_mode=stat.S_IFDIR | 0o750, st_uid=1103, st_gid=1200)
        sock = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=1103, st_gid=1200, st_nlink=1)
        validate_executor_socket_metadata(parent, sock, expected_uid=1103, expected_gid=1200)
        invalid = (
            (SimpleNamespace(**{**parent.__dict__, "st_mode": stat.S_IFDIR | 0o770}), sock),
            (SimpleNamespace(**{**parent.__dict__, "st_uid": 1102}), sock),
            (parent, SimpleNamespace(**{**sock.__dict__, "st_mode": stat.S_IFSOCK | 0o666})),
            (parent, SimpleNamespace(**{**sock.__dict__, "st_gid": 1201})),
            (parent, SimpleNamespace(**{**sock.__dict__, "st_nlink": 2})),
        )
        for bad_parent, bad_socket in invalid:
            with self.subTest(parent=bad_parent, socket=bad_socket), self.assertRaises(PermissionError):
                validate_executor_socket_metadata(
                    bad_parent, bad_socket, expected_uid=1103, expected_gid=1200
                )

    def test_executor_instance_handshake_checks_peer_uid_and_response_shape(self):
        instance_id = "a" * 64
        with patch("nexbridge_agent.broker_service.socket.socket") as socket_factory, patch(
            "nexbridge_agent.broker_service.peer_credentials",
            return_value=SimpleNamespace(uid=1103),
        ), patch("nexbridge_agent.broker_service.send_json") as send, patch(
            "nexbridge_agent.broker_service.receive_json",
            return_value={"ok": True, "executor_instance_id": instance_id},
        ):
            socket_factory.return_value.__enter__.return_value = socket_factory.return_value
            self.assertEqual(
                request_executor_instance_id("@nexbridge-executor-broker", executor_uid=1103),
                instance_id,
            )
            send.assert_called_once_with(socket_factory.return_value, {"hello": True})

        with patch("nexbridge_agent.broker_service.socket.socket") as socket_factory, patch(
            "nexbridge_agent.broker_service.peer_credentials",
            return_value=SimpleNamespace(uid=1104),
        ):
            socket_factory.return_value.__enter__.return_value = socket_factory.return_value
            with self.assertRaises(PermissionError):
                request_executor_instance_id("@nexbridge-executor-broker", executor_uid=1103)

    def test_one_shot_client_rejects_process_lifecycle_operations(self):
        for operation in ("package_script", "stop_process", "restart_process"):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                asyncio.run(request_execution(
                    socket_name="@nexbridge-unused-broker",
                    broker_uid=os.getuid(),
                    request_id=f"blocked-{operation}",
                    project="sample",
                    operation=operation,
                    argv=["/usr/bin/npm", "run", "dev"],
                ))

    def test_agent_request_is_approved_and_forwarded_without_exposing_grant(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            project = root / "sample"
            project.mkdir()
            (project / "package.json").write_text("{}")

            suffix = str(os.getpid())
            executor_name = f"@nexbridge-executor-flow-{suffix}"
            broker_name = f"@nexbridge-owner-broker-flow-{suffix}"
            authority = HMACGrantAuthority(b"q" * 32, f"executor-flow-{suffix}")
            executor_handler = ExecutorRequestHandler(
                granted_root=root,
                broker_uid=os.getuid(),
                authority=authority,
            )
            executor_server = ExecutorUnixServer(
                socket_path=Path(executor_name),
                handler=executor_handler,
            )
            executor_server.bind()
            executor_thread = threading.Thread(target=executor_server.serve_forever, daemon=True)
            executor_thread.start()

            prompt = AutoApprovePrompt()
            broker_server = OwnerBrokerServer(
                socket_name=broker_name,
                agent_uid=os.getuid(),
                executor_socket_name=executor_name,
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"sample"},
                prompt=prompt,
                authority=authority,
            )
            broker_server.bind()
            broker_thread = threading.Thread(target=broker_server.serve_forever, daemon=True)
            broker_thread.start()
            try:
                result = asyncio.run(request_execution(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    request_id="broker-flow-1",
                    project="sample",
                    operation="command_console",
                    argv=["/usr/bin/python3", "-c", "print('broker-to-executor-ok')"],
                    operator_email="untrusted@example.test",
                ))
                self.assertTrue(result["ok"])
                self.assertIn("broker-to-executor-ok", result["output"])
                self.assertEqual(result["request_id"], "broker-flow-1")
                self.assertNotIn("grant", result)
                replay = asyncio.run(request_execution(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    request_id="broker-flow-1",
                    project="sample",
                    operation="command_console",
                    argv=["/usr/bin/python3", "-c", "print('broker-to-executor-ok')"],
                ))
                self.assertFalse(replay["ok"])
                self.assertEqual(replay["error"], "PermissionError")
                self.assertEqual(prompt.calls, 1)
            finally:
                broker_server.stop()
                executor_server.stop()
                broker_thread.join(timeout=2)
                executor_thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
