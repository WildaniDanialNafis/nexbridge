import asyncio
import os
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


    def test_process_lifecycle_is_brokered_and_grants_are_not_returned(self):
        from nexbridge_agent.broker_service import request_process
        from nexbridge_agent.executor_process_service import ExecutorProcessRequestHandler
        from nexbridge_agent.executor_processes import ExecutorProcessTable

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            project = root / "sample"
            project.mkdir()
            (project / "package.json").write_text("{}")
            suffix = str(os.getpid())
            executor_name = f"@nexbridge-process-executor-{suffix}"
            broker_name = f"@nexbridge-process-broker-{suffix}"
            authority = HMACGrantAuthority(b"r" * 32, f"process-broker-{suffix}")
            table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10)
            process_handler = ExecutorProcessRequestHandler(
                granted_root=root,
                broker_uid=os.getuid(),
                authority=authority,
                controller=None,
            )
            process_handler.controller.process_table = table
            executor_server = ExecutorUnixServer(
                socket_path=Path(executor_name),
                handler=process_handler,
            )
            executor_server.bind()
            executor_thread = threading.Thread(target=executor_server.serve_forever, daemon=True)
            executor_thread.start()

            prompt = AutoApprovePrompt()
            broker_server = OwnerBrokerServer(
                socket_name=broker_name,
                agent_uid=os.getuid(),
                executor_socket_name=f"@nexbridge-unused-one-shot-{suffix}",
                executor_uid=os.getuid(),
                executor_process_socket_name=executor_name,
                granted_root=root,
                granted_projects={"sample"},
                prompt=prompt,
                authority=authority,
            )
            broker_server.bind()
            broker_thread = threading.Thread(target=broker_server.serve_forever, daemon=True)
            broker_thread.start()
            try:
                argv = ["/usr/bin/python3", "-c", "import time; print('broker-process-ok', flush=True); time.sleep(10)"]
                started = asyncio.run(request_process(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    request_id="process-broker-start-1",
                    action="start",
                    project="sample",
                    operation="command_console",
                    argv=argv,
                ))
                self.assertTrue(started["ok"])
                self.assertNotIn("grant", started)
                process_id = started["process_id"]

                listed = asyncio.run(request_process(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    request_id="process-broker-list-1",
                    action="list",
                    project="sample",
                ))
                self.assertTrue(listed["ok"])
                self.assertEqual(listed["processes"][0]["process_id"], process_id)

                read = asyncio.run(request_process(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    request_id="process-broker-read-1",
                    action="read",
                    project="sample",
                    process_id=process_id,
                    after_sequence=0,
                ))
                self.assertTrue(read["ok"])
                self.assertEqual(read["process_id"], process_id)

                stopped = asyncio.run(request_process(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    request_id="process-broker-stop-1",
                    action="stop",
                    project="sample",
                    operation="stop_process",
                    argv=["nexbridge-process-stop", process_id],
                    process_id=process_id,
                ))
                self.assertTrue(stopped["ok"])
                self.assertEqual(stopped["status"], "stopped")
                self.assertNotIn("grant", stopped)
                self.assertEqual(prompt.calls, 2)

                replay = asyncio.run(request_process(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    request_id="process-broker-start-1",
                    action="start",
                    project="sample",
                    operation="command_console",
                    argv=argv,
                ))
                self.assertFalse(replay["ok"])
                self.assertEqual(replay["error"], "PermissionError")
            finally:
                broker_server.stop()
                executor_server.stop()
                broker_thread.join(timeout=2)
                executor_thread.join(timeout=2)
                process_handler.shutdown()


if __name__ == "__main__":
    unittest.main()
