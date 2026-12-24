import asyncio
import os
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch
from pathlib import Path

from nexbridge_agent.approval_protocol import HMACGrantAuthority
from nexbridge_agent.broker_service import OwnerBrokerServer, request_execution, request_process_rpc
from nexbridge_agent.project_store_client import BoundWorkspace, SnapshotScript
from nexbridge_agent.executor_service import ExecutorRequestHandler, ExecutorUnixServer


class AutoApprovePrompt:
    def __init__(self):
        self.calls = 0
        self.commands = []

    async def approve(self, *, project, operation, command, operator=None):
        self.calls += 1
        self.commands.append(command)
        return True


class FakeProjectStoreClient:
    def __init__(self, snapshot_script):
        self.snapshot_script = snapshot_script
        self.calls = []
        self.workspace = BoundWorkspace(
            workspace_id="workspace_identifier_123",
            project_id=snapshot_script.project_id,
            snapshot_id=snapshot_script.snapshot_id,
            digest=snapshot_script.digest,
            source_generation=snapshot_script.source_generation,
            executor_uid=os.getuid(),
        )

    def inspect_script(self, *, project_id, script_name):
        self.calls.append((project_id, script_name))
        return self.snapshot_script

    def create_workspace(self, snapshot, *, executor_uid):
        if snapshot is not self.snapshot_script or executor_uid != os.getuid():
            raise PermissionError("unexpected workspace binding")
        return self.workspace


class BrokerExecutorFlowTest(unittest.TestCase):
    def test_package_script_approval_uses_authenticated_snapshot_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            project = root / "sample"
            project.mkdir()
            (project / "package.json").write_text('{"scripts":{"build":"source script must not be displayed"}}')
            suffix = str(os.getpid())
            snapshot_script = SnapshotScript(
                project_id="sample",
                snapshot_id="snapshot_identifier_123",
                digest="a" * 64,
                source_generation="b" * 64,
                file_count=1,
                total_bytes=128,
                script_name="build",
                script_body="echo trusted immutable snapshot",
                package_json_sha256="c" * 64,
            )
            store_client = FakeProjectStoreClient(snapshot_script)
            prompt = AutoApprovePrompt()
            authority = HMACGrantAuthority(b"q" * 32, f"snapshot-broker-{suffix}")
            broker = OwnerBrokerServer(
                socket_name=f"@nexbridge-snapshot-broker-{suffix}",
                agent_uid=os.getuid(),
                executor_socket_name=str(Path(temp) / "executor.sock"),
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"sample"},
                prompt=prompt,
                authority=authority,
                project_store_client=store_client,
            )
            with patch(
                "nexbridge_agent.broker_service.execute_process_rpc",
                new=AsyncMock(return_value={"ok": True, "process_id": "process_1234567890123456", "status": "running"}),
            ) as execute:
                result = asyncio.run(broker._process_rpc({
                    "action": "start",
                    "request_id": "snapshot-approval-001",
                    "project": "sample",
                    "argv": ["/usr/bin/npm", "run", "build"],
                    "operator_email": None,
                }))
            self.assertTrue(result["ok"])
            self.assertEqual(store_client.calls, [("sample", "build")])
            self.assertEqual(prompt.calls, 1)
            prompt_command = prompt.commands[0]
            self.assertIn("echo trusted immutable snapshot", prompt_command)
            self.assertNotIn("source script must not be displayed", prompt_command)
            self.assertIn("snapshot SHA-256: " + "a" * 64, prompt_command)
            self.assertIn("package.json SHA-256: " + "c" * 64, prompt_command)
            rpc = execute.await_args.kwargs["rpc"]
            self.assertEqual(rpc["operation"], "package_script")
            self.assertEqual(rpc["argv"], ["/usr/bin/npm", "run", "build"])
            self.assertEqual(rpc["project_id"], snapshot_script.project_id)
            self.assertEqual(rpc["snapshot_id"], snapshot_script.snapshot_id)
            self.assertEqual(rpc["snapshot_digest"], snapshot_script.digest)
            self.assertEqual(rpc["source_generation"], snapshot_script.source_generation)
            self.assertEqual(rpc["workspace_id"], store_client.workspace.workspace_id)
            self.assertFalse({"project_path", "cwd"} & set(rpc))

    def test_package_script_fails_closed_without_project_store_client(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            project = root / "sample"
            project.mkdir()
            (project / "package.json").write_text("{}")
            broker = OwnerBrokerServer(
                socket_name="@nexbridge-snapshot-missing-store",
                agent_uid=os.getuid(),
                executor_socket_name=str(Path(temp) / "executor.sock"),
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"sample"},
                prompt=AutoApprovePrompt(),
                authority=HMACGrantAuthority(b"q" * 32, "snapshot-missing-store"),
            )
            with self.assertRaisesRegex(PermissionError, "authenticated Project Store"):
                asyncio.run(broker._process_rpc({
                    "action": "start",
                    "request_id": "snapshot-no-store-001",
                    "project": "sample",
                    "argv": ["/usr/bin/npm", "run", "build"],
                    "operator_email": None,
                }))

    def test_process_read_and_list_do_not_claim_or_mutate_broker_replay_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            broker = OwnerBrokerServer(
                socket_name="@nexbridge-readonly-rpc-test",
                agent_uid=os.getuid(),
                executor_socket_name="@nexbridge-executor-readonly-test",
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"sample"},
                prompt=AutoApprovePrompt(),
                authority=HMACGrantAuthority(b"q" * 32, "readonly-rpc-test"),
                project_store_client=object(),
                state_dir=Path(temp) / "broker-state",
            )
            process_id = "process_identifier_123456"
            broker._workspace_by_process_id[process_id] = BoundWorkspace(
                workspace_id="workspace_identifier_123",
                project_id="sample",
                snapshot_id="snapshot_identifier_123",
                digest="a" * 64,
                source_generation="b" * 64,
                executor_uid=os.getuid(),
            )

            async def executor_rpc(**kwargs):
                if kwargs["rpc"]["action"] == "read":
                    return {"ok": True, "status": "running", "exit_code": None, "lines": []}
                if kwargs["rpc"]["action"] == "list":
                    return {"ok": True, "processes": []}
                raise AssertionError(kwargs["rpc"]["action"])

            with patch("nexbridge_agent.broker_service.execute_process_rpc", new=AsyncMock(side_effect=executor_rpc)) as execute:
                read_result = asyncio.run(broker._process_rpc({
                    "action": "read", "request_id": "read-only-read-001",
                    "project": "sample", "process_id": process_id, "after_sequence": 0,
                }))
                list_result = asyncio.run(broker._process_rpc({
                    "action": "list", "request_id": "read-only-list-001", "project": "sample",
                }))

            self.assertTrue(read_result["ok"])
            self.assertTrue(list_result["ok"])
            self.assertEqual([call.kwargs["rpc"]["action"] for call in execute.await_args_list], ["read", "list"])
            self.assertEqual(broker._seen_request_ids, set())
            with sqlite3.connect(broker.state_database) as database:
                (claimed,) = database.execute("SELECT COUNT(*) FROM claimed_requests").fetchone()
            self.assertEqual(claimed, 0)

    def test_process_read_rejects_process_not_bound_to_requested_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            broker = OwnerBrokerServer(
                socket_name="@nexbridge-read-project-test",
                agent_uid=os.getuid(),
                executor_socket_name="@nexbridge-executor-read-project-test",
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"sample", "other"},
                prompt=AutoApprovePrompt(),
                authority=HMACGrantAuthority(b"q" * 32, "readonly-project-test"),
                project_store_client=object(),
                state_dir=Path(temp) / "broker-state",
            )
            process_id = "process_identifier_123456"
            broker._workspace_by_process_id[process_id] = BoundWorkspace(
                workspace_id="workspace_identifier_123",
                project_id="sample",
                snapshot_id="snapshot_identifier_123",
                digest="a" * 64,
                source_generation="b" * 64,
                executor_uid=os.getuid(),
            )
            with patch("nexbridge_agent.broker_service.execute_process_rpc", new=AsyncMock()) as execute:
                with self.assertRaisesRegex(PermissionError, "not registered to this project"):
                    asyncio.run(broker._process_rpc({
                        "action": "read", "request_id": "read-other-project-001",
                        "project": "other", "process_id": process_id, "after_sequence": 0,
                    }))
                execute.assert_not_awaited()
            self.assertEqual(broker._seen_request_ids, set())

    def test_git_status_process_rpc_is_rejected_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir()
            broker = OwnerBrokerServer(
                socket_name="@nexbridge-git-status-rpc-test",
                agent_uid=os.getuid(),
                executor_socket_name="@nexbridge-executor-git-status-test",
                executor_uid=os.getuid(),
                granted_root=root,
                granted_projects={"sample"},
                prompt=AutoApprovePrompt(),
                authority=HMACGrantAuthority(b"q" * 32, "git-status-rpc-test"),
            )
            with patch("nexbridge_agent.broker_service.execute_process_rpc", new=AsyncMock()) as execute:
                with self.assertRaisesRegex(ValueError, "action tidak dikenal"):
                    asyncio.run(broker._process_rpc({
                        "action": "git_status", "request_id": "git-status-disabled-001",
                        "project": "sample", "process_id": "process_identifier_123456",
                    }))
                execute.assert_not_awaited()

    def test_process_client_rejects_git_status_action(self):
        with self.assertRaisesRegex(ValueError, "action tidak dikenal"):
            asyncio.run(request_process_rpc(
                socket_name="@nexbridge-unused-broker",
                broker_uid=os.getuid(),
                action="git_status",
                request_id="git-status-client-disabled",
                project="sample",
                process_id="process_identifier_123456",
            ))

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

    def test_agent_legacy_execution_is_rejected_without_exposing_grant(self):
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
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["error"], "PermissionError")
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
                self.assertEqual(prompt.calls, 0)
            finally:
                broker_server.stop()
                executor_server.stop()
                broker_thread.join(timeout=2)
                executor_thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()


class BrokerRestartRecoveryTest(unittest.TestCase):
    def test_replay_guard_survives_broker_service_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "grants"
            root.mkdir(mode=0o700)
            state_dir = Path(temp) / "broker-state"
            suffix = str(os.getpid())
            options = {
                "socket_name": f"@nexbridge-restart-{suffix}",
                "agent_uid": os.getuid(),
                "executor_socket_name": str(Path(temp) / "executor.sock"),
                "executor_uid": os.getuid(),
                "granted_root": root,
                "granted_projects": {"restart-fixture"},
                "prompt": AutoApprovePrompt(),
                "authority": HMACGrantAuthority(b"r" * 32, f"restart-{suffix}"),
                "state_dir": state_dir,
            }

            first_process = OwnerBrokerServer(**options)
            first_process._claim_request_id("restart-replay-guard-0001")

            # Reconstructing the service object models a fresh Broker process
            # after systemd restart; durable state, not process memory, must
            # prevent the old request from being approved a second time.
            restarted_process = OwnerBrokerServer(**options)
            with self.assertRaisesRegex(PermissionError, "sudah pernah diproses"):
                restarted_process._claim_request_id("restart-replay-guard-0001")
