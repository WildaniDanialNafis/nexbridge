import asyncio
import hashlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import HMACGrantAuthority
from nexbridge_agent.broker_service import OwnerBrokerServer, request_process_rpc
from nexbridge_agent.executor_process_control import ExecutorProcessController
from nexbridge_agent.executor_processes import ExecutorProcessTable
from nexbridge_agent.executor_service import ExecutorRequestHandler, ExecutorUnixServer
from nexbridge_agent.project_store_client import BoundWorkspace, SnapshotScript


class AutoApprovePrompt:
    def __init__(self):
        self.calls = []

    async def approve(self, *, project, operation, command, operator=None):
        self.calls.append((project, operation, command, operator))
        return True


class FakeProjectStoreClient:
    def __init__(self, snapshot_script):
        self.snapshot_script = snapshot_script
        self.calls = []

    def inspect_script(self, *, project_id, script_name):
        self.calls.append((project_id, script_name))
        if project_id != self.snapshot_script.project_id or script_name != self.snapshot_script.script_name:
            raise PermissionError("Unexpected snapshot script request.")
        return self.snapshot_script

    def create_workspace(self, snapshot, *, executor_uid):
        if snapshot is not self.snapshot_script:
            raise PermissionError("Unexpected snapshot identity.")
        return BoundWorkspace(
            workspace_id="workspace_identifier_rpc",
            project_id=snapshot.project_id,
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=executor_uid,
        )


class BrokerExecutorProcessRpcTest(unittest.TestCase):
    def test_legacy_executor_rejects_workspace_rpc_without_path_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            project = root / "sample"
            project.mkdir()
            package_manifest = '{"scripts":{"dev":"node server.js"}}'
            (project / "package.json").write_text(package_manifest)
            snapshot_client = FakeProjectStoreClient(SnapshotScript(
                project_id="sample",
                snapshot_id="snapshot_identifier_rpc",
                digest="a" * 64,
                source_generation="b" * 64,
                file_count=1,
                total_bytes=128,
                script_name="dev",
                script_body="node server.js",
                package_json_sha256=hashlib.sha256(package_manifest.encode("utf-8")).hexdigest(),
            ))
            binary = Path(temp) / "npm"
            binary.write_text(
                "#!/usr/bin/python3\n"
                "import sys, time\n"
                "print('broker process ready', flush=True)\n"
                "if len(sys.argv) > 2 and sys.argv[2] == 'dev': time.sleep(10)\n"
            )
            binary.chmod(0o755)
            argv = [str(binary), "run", "dev"]

            suffix = str(os.getpid())
            executor_name = f"@nexbridge-executor-rpc-{suffix}"
            broker_name = f"@nexbridge-owner-broker-rpc-{suffix}"
            authority = HMACGrantAuthority(b"p" * 32, f"executor-rpc-{suffix}")
            table = ExecutorProcessTable(max_active=2, max_runtime_seconds=20)
            controller = ExecutorProcessController(
                granted_root=root,
                granted_projects={"sample"},
                authority=authority,
                process_table=table,
            )
            handler = ExecutorRequestHandler(
                granted_root=root,
                broker_uid=os.getuid(),
                authority=authority,
                process_controller=controller,
            )
            executor = ExecutorUnixServer(
                socket_path=Path(executor_name),
                handler=handler,
            )
            executor.bind()
            executor_thread = threading.Thread(target=executor.serve_forever, daemon=True)
            executor_thread.start()

            prompt = AutoApprovePrompt()
            broker = OwnerBrokerServer(
                socket_name=broker_name,
                agent_uid=os.getuid(),
                executor_socket_name=executor_name,
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"sample"},
                prompt=prompt,
                authority=authority,
                project_store_client=snapshot_client,
            )
            broker.bind()
            broker_thread = threading.Thread(target=broker.serve_forever, daemon=True)
            broker_thread.start()
            try:
                started = asyncio.run(request_process_rpc(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    action="start",
                    request_id="broker-process-start-1",
                    project="sample",
                    argv=argv,
                    operator_email="untrusted@example.test",
                ))
                # The active Executor in this test is intentionally the legacy
                # path-bearing handler. Broker must fail closed rather than fall
                # back to sending project_path/cwd to it.
                self.assertFalse(started["ok"])
                self.assertNotIn("process_id", started)
                self.assertEqual(len(prompt.calls), 1)
                self.assertEqual(snapshot_client.calls, [("sample", "dev")])
                return
                process_id = started["process_id"]
                self.assertEqual(len(prompt.calls), 1)
                self.assertEqual(snapshot_client.calls, [("sample", "dev")])

                deadline = time.monotonic() + 3
                output = asyncio.run(request_process_rpc(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    action="read",
                    request_id="broker-process-read-1",
                    project="sample",
                    process_id=process_id,
                    after_sequence=0,
                ))
                while not output["lines"] and time.monotonic() < deadline:
                    time.sleep(0.02)
                    output = asyncio.run(request_process_rpc(
                        socket_name=broker_name,
                        broker_uid=os.getuid(),
                        action="read",
                        request_id=f"broker-process-read-{int(time.monotonic() * 1000)}",
                        project="sample",
                        process_id=process_id,
                        after_sequence=0,
                    ))
                self.assertIn("broker process ready", [line["line"] for line in output["lines"]])
                listed = asyncio.run(request_process_rpc(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    action="list",
                    request_id="broker-process-list-1",
                    project="sample",
                ))
                self.assertEqual([item["process_id"] for item in listed["processes"]], [process_id])
                listed_again = asyncio.run(request_process_rpc(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    action="list",
                    request_id="broker-process-list-1",
                    project="sample",
                ))
                self.assertEqual([item["process_id"] for item in listed_again["processes"]], [process_id])
                self.assertEqual(len(prompt.calls), 1, "read/list must not trigger owner approval or consume mutation replay IDs")

                stopped = asyncio.run(request_process_rpc(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    action="stop",
                    request_id="broker-process-stop-1",
                    project="sample",
                    process_id=process_id,
                    operator_email="untrusted@example.test",
                ))
                self.assertTrue(stopped["ok"])
                self.assertEqual(stopped["status"], "stopped")
                self.assertEqual(len(prompt.calls), 2)
                self.assertEqual(prompt.calls[1][1], "stop_process")
                self.assertIn(process_id, prompt.calls[1][2])

                replay = asyncio.run(request_process_rpc(
                    socket_name=broker_name,
                    broker_uid=os.getuid(),
                    action="stop",
                    request_id="broker-process-stop-1",
                    project="sample",
                    process_id=process_id,
                ))
                self.assertFalse(replay.get("ok", True))
                self.assertEqual(len(prompt.calls), 2)
            finally:
                broker.stop()
                executor.stop()
                broker_thread.join(timeout=2)
                executor_thread.join(timeout=2)

    def test_broker_rejects_ungranted_project_before_executor_rpc(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            project = root / "sample"
            project.mkdir()
            (project / "package.json").write_text("{}")
            suffix = str(os.getpid())
            authority = HMACGrantAuthority(b"u" * 32, f"ungranted-{suffix}")
            prompt = AutoApprovePrompt()
            broker = OwnerBrokerServer(
                socket_name=f"@nexbridge-broker-ungranted-{suffix}",
                agent_uid=os.getuid(),
                executor_socket_name=f"@nexbridge-executor-missing-{suffix}",
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"another-project"},
                prompt=prompt,
                authority=authority,
            )
            with self.assertRaises(PermissionError):
                broker._validate_project("sample")
            self.assertEqual(prompt.calls, [])


if __name__ == "__main__":
    unittest.main()
