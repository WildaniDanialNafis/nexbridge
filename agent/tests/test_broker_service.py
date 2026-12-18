import asyncio
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import HMACGrantAuthority
from nexbridge_agent.broker_service import OwnerBrokerServer, request_execution
from nexbridge_agent.executor_service import ExecutorRequestHandler, ExecutorUnixServer


class AutoApprovePrompt:
    def __init__(self):
        self.calls = 0

    async def approve(self, *, project, operation, command, operator=None):
        self.calls += 1
        return True


class BrokerExecutorFlowTest(unittest.TestCase):
    def test_broker_accepts_only_absolute_non_symlink_executor_socket_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            grants = root / "grants"
            grants.mkdir()
            project = grants / "sample"
            project.mkdir()
            (project / "package.json").write_text("{}")
            socket_path = root / "runtime" / "executor.sock"
            socket_path.parent.mkdir(mode=0o700)
            broker = OwnerBrokerServer(
                socket_name="@nexbridge-owner-broker-test",
                agent_uid=os.getuid(),
                executor_socket_name=str(socket_path),
                executor_uid=os.getuid(),
                granted_root=grants,
                granted_projects={"sample"},
                prompt=AutoApprovePrompt(),
                authority=HMACGrantAuthority(b"q" * 32, "executor-filesystem-socket-test"),
            )
            self.assertEqual(broker.executor_socket_name, str(socket_path))
            alias = root / "runtime-alias"
            alias.symlink_to(socket_path.parent, target_is_directory=True)
            with self.assertRaises(ValueError):
                OwnerBrokerServer(
                    socket_name="@nexbridge-owner-broker-test-2",
                    agent_uid=os.getuid(),
                    executor_socket_name=str(alias / "executor.sock"),
                    executor_uid=os.getuid(),
                    granted_root=grants,
                    granted_projects={"sample"},
                    prompt=AutoApprovePrompt(),
                    authority=HMACGrantAuthority(b"q" * 32, "executor-filesystem-socket-test-2"),
                )

    def test_executor_filesystem_socket_uses_private_directory_and_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            runtime.mkdir(mode=0o700)
            grants = Path(temporary) / "grants"
            grants.mkdir()
            project = grants / "sample"
            project.mkdir()
            (project / "package.json").write_text("{}")
            handler = ExecutorRequestHandler(
                granted_root=grants,
                broker_uid=os.getuid(),
                authority=HMACGrantAuthority(b"q" * 32, "executor-filesystem-socket-bind"),
            )
            socket_path = runtime / "executor.sock"
            server = ExecutorUnixServer(socket_path=socket_path, handler=handler)
            server.bind()
            info = socket_path.lstat()
            self.assertTrue(stat.S_ISSOCK(info.st_mode))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
            server.stop()
            server.serve_forever()
            self.assertFalse(socket_path.exists())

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
            executor_runtime = Path(temp) / "executor-runtime"
            executor_runtime.mkdir(mode=0o700)
            executor_name = str(executor_runtime / "executor.sock")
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
