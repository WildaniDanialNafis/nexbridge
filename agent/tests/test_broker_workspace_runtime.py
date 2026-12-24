from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from nexbridge_agent.approval_protocol import HMACGrantAuthority
from nexbridge_agent.broker_service import OwnerBrokerServer
from nexbridge_agent.project_store_client import BoundWorkspace, SnapshotScript


class _Approve:
    async def approve(self, *, project, operation, command, operator=None):
        return True


class _ProjectStore:
    def __init__(self):
        self.snapshot = SnapshotScript(
            project_id="sample",
            snapshot_id="snapshot_identifier_123",
            digest="a" * 64,
            source_generation="b" * 64,
            file_count=1,
            total_bytes=100,
            script_name="build",
            script_body="echo build",
            package_json_sha256="c" * 64,
        )
        self.workspace = BoundWorkspace(
            workspace_id="workspace_identifier_123",
            project_id="sample",
            snapshot_id=self.snapshot.snapshot_id,
            digest=self.snapshot.digest,
            source_generation=self.snapshot.source_generation,
            executor_uid=1002,
        )
        self.created: list[tuple[object, int]] = []
        self.released: list[tuple[object, int]] = []

    def inspect_script(self, *, project_id, script_name):
        if project_id != "sample" or script_name != "build":
            raise PermissionError("unexpected snapshot script")
        return self.snapshot

    def create_workspace(self, snapshot, *, executor_uid):
        self.created.append((snapshot, executor_uid))
        return self.workspace

    def release_workspace(self, workspace, *, executor_uid):
        self.released.append((workspace, executor_uid))


class BrokerWorkspaceRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name) / "projects"
        root.mkdir()
        (root / "sample").mkdir()
        (root / "sample" / "package.json").write_text('{"scripts":{"build":"echo build"}}')
        self.store = _ProjectStore()
        self.prompt = _Approve()
        self.broker = OwnerBrokerServer(
            socket_name="@nexbridge-workspace-runtime-test",
            agent_uid=1001,
            executor_socket_name=str(Path(self.temp.name) / "executor.sock"),
            executor_uid=1002,
            granted_root=root,
            granted_projects={"sample"},
            prompt=self.prompt,
            authority=HMACGrantAuthority(b"w" * 32, "broker-workspace-runtime-test"),
            project_store_client=self.store,  # type: ignore[arg-type]
        )

    def tearDown(self):
        self.temp.cleanup()

    def _start_payload(self):
        return {
            "action": "start",
            "request_id": "workspace-start-0001",
            "project": "sample",
            "argv": ["/usr/bin/npm", "run", "build"],
            "operator_email": None,
        }

    def test_start_creates_workspace_and_sends_only_opaque_identity(self):
        process_id = "process_1234567890123456"
        with patch(
            "nexbridge_agent.broker_service.execute_process_rpc",
            new=AsyncMock(return_value={"ok": True, "process_id": process_id, "status": "running"}),
        ) as execute:
            result = asyncio.run(self.broker._process_rpc(self._start_payload()))

        self.assertTrue(result["ok"])
        self.assertEqual(self.store.created, [(self.store.snapshot, 1002)])
        rpc = execute.await_args.kwargs["rpc"]
        self.assertEqual(rpc["action"], "start")
        self.assertEqual(rpc["workspace_id"], self.store.workspace.workspace_id)
        self.assertEqual(rpc["project_id"], "sample")
        self.assertEqual(rpc["snapshot_id"], self.store.snapshot.snapshot_id)
        self.assertEqual(rpc["package_manifest_sha256"], self.store.snapshot.package_json_sha256)
        self.assertFalse({"project_path", "cwd"} & set(rpc))
        self.assertEqual(self.broker._workspace_by_process_id[process_id], self.store.workspace)

    def test_read_routes_using_registered_workspace_without_paths(self):
        process_id = "process_1234567890123456"
        self.broker._workspace_by_process_id[process_id] = self.store.workspace
        with patch(
            "nexbridge_agent.broker_service.execute_process_rpc",
            new=AsyncMock(return_value={"ok": True, "process_id": process_id, "lines": []}),
        ) as execute:
            result = asyncio.run(self.broker._process_rpc({
                "action": "read",
                "request_id": "workspace-read-0001",
                "project": "sample",
                "process_id": process_id,
                "after_sequence": 0,
            }))
        self.assertTrue(result["ok"])
        rpc = execute.await_args.kwargs["rpc"]
        self.assertEqual(rpc["workspace_id"], self.store.workspace.workspace_id)
        self.assertFalse({"project_path", "cwd"} & set(rpc))

    def test_list_routes_only_known_workspaces_for_project(self):
        self.broker._workspace_by_process_id["process_1234567890123456"] = self.store.workspace
        with patch(
            "nexbridge_agent.broker_service.execute_process_rpc",
            new=AsyncMock(return_value={"ok": True, "processes": [{"process_id": "process_1234567890123456"}]}),
        ) as execute:
            result = asyncio.run(self.broker._process_rpc({
                "action": "list",
                "request_id": "workspace-list-0001",
                "project": "sample",
            }))
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["processes"]), 1)
        rpc = execute.await_args.kwargs["rpc"]
        self.assertEqual(rpc["action"], "list")
        self.assertEqual(rpc["workspace_id"], self.store.workspace.workspace_id)
        self.assertFalse({"project_path", "cwd"} & set(rpc))

    def test_stop_uses_workspace_bound_one_time_grant_and_retains_history_mapping(self):
        process_id = "process_1234567890123456"
        self.broker._workspace_by_process_id[process_id] = self.store.workspace
        with patch(
            "nexbridge_agent.broker_service.execute_process_rpc",
            new=AsyncMock(return_value={"ok": True, "process_id": process_id, "status": "stopped"}),
        ) as execute:
            result = asyncio.run(self.broker._process_rpc({
                "action": "stop",
                "request_id": "workspace-stop-0001",
                "project": "sample",
                "process_id": process_id,
                "operator_email": None,
            }))
        self.assertTrue(result["ok"])
        self.assertEqual(execute.await_args.kwargs["rpc"]["workspace_id"], self.store.workspace.workspace_id)
        self.assertIsNotNone(execute.await_args.kwargs["grant"])
        self.assertEqual(self.broker._workspace_by_process_id[process_id], self.store.workspace)

    def test_unknown_or_cross_project_process_fails_closed(self):
        with self.assertRaises(PermissionError):
            asyncio.run(self.broker._process_rpc({
                "action": "read",
                "request_id": "workspace-read-0002",
                "project": "sample",
                "process_id": "process_1234567890123456",
                "after_sequence": 0,
            }))


    def test_list_correlates_multiple_workspaces_by_workspace_identity(self):
        first_process = "process_1234567890123456"
        second_process = "process_2234567890123456"
        second_workspace = BoundWorkspace(
            workspace_id="workspace_identifier_456",
            project_id="sample",
            snapshot_id="snapshot_identifier_456",
            digest="d" * 64,
            source_generation="e" * 64,
            executor_uid=1002,
        )
        self.broker._workspace_by_process_id[first_process] = self.store.workspace
        self.broker._workspace_by_process_id[second_process] = second_workspace
        with patch(
            "nexbridge_agent.broker_service.execute_process_rpc",
            new=AsyncMock(side_effect=[
                {"ok": True, "processes": [{"process_id": first_process}]},
                {"ok": True, "processes": [{"process_id": second_process}]},
            ]),
        ) as execute:
            result = asyncio.run(self.broker._process_rpc({
                "action": "list",
                "request_id": "workspace-list-multi-0001",
                "project": "sample",
            }))

        self.assertTrue(result["ok"])
        self.assertEqual(
            {item["process_id"] for item in result["processes"]},
            {first_process, second_process},
        )
        calls = execute.await_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            {call.kwargs["rpc"]["workspace_id"] for call in calls},
            {self.store.workspace.workspace_id, second_workspace.workspace_id},
        )
        self.assertEqual(
            {call.kwargs["rpc"]["request_id"] for call in calls},
            {"workspace-list-multi-0001"},
        )
        self.assertTrue(all(
            not ({"project_path", "cwd"} & set(call.kwargs["rpc"]))
            for call in calls
        ))

    def test_list_request_id_replay_is_read_only_after_a_prior_action(self):
        request_id = "cross-action-replay-0001"
        self.broker._claim_request_id(request_id)
        with patch(
            "nexbridge_agent.broker_service.execute_process_rpc",
            new=AsyncMock(return_value={"ok": True, "processes": []}),
        ) as execute:
            result = asyncio.run(self.broker._process_rpc({
                "action": "list",
                "request_id": request_id,
                "project": "sample",
            }))
        self.assertTrue(result["ok"])
        self.assertEqual(self.broker._seen_request_ids, {request_id})
        execute.assert_not_awaited()

    def test_request_id_replay_survives_broker_restart(self):
        request_id = "durable-replay-after-restart-0001"
        self.broker._claim_request_id(request_id)
        restarted = OwnerBrokerServer(
            socket_name="@nexbridge-workspace-runtime-restarted-test",
            agent_uid=1001,
            executor_socket_name=str(Path(self.temp.name) / "executor.sock"),
            executor_uid=1002,
            granted_root=self.broker.granted_root,
            granted_projects={"sample"},
            prompt=self.prompt,
            authority=HMACGrantAuthority(b"w" * 32, "broker-workspace-runtime-restarted-test"),
            project_store_client=self.store,  # type: ignore[arg-type]
        )
        with self.assertRaises(PermissionError):
            restarted._claim_request_id(request_id)


    def _restarted_broker(self):
        return OwnerBrokerServer(
            socket_name="@nexbridge-workspace-runtime-restarted-test",
            agent_uid=1001,
            executor_socket_name=str(Path(self.temp.name) / "executor.sock"),
            executor_uid=1002,
            granted_root=self.broker.granted_root,
            granted_projects={"sample"},
            prompt=self.prompt,
            authority=HMACGrantAuthority(b"w" * 32, "broker-workspace-runtime-restarted-test"),
            project_store_client=self.store,  # type: ignore[arg-type]
        )

    def test_process_workspace_mapping_is_restored_after_broker_restart(self):
        process_id = "process_3234567890123456"
        self.broker._persist_workspace_mapping(process_id, self.store.workspace)
        self.broker._workspace_by_process_id[process_id] = self.store.workspace
        restarted = self._restarted_broker()
        self.assertEqual(
            restarted._workspace_by_process_id.get(process_id),
            self.store.workspace,
            "Broker restart lost the process-to-workspace recovery mapping.",
        )

    def test_executor_start_failure_releases_unstarted_workspace(self):
        with patch(
            "nexbridge_agent.broker_service.execute_process_rpc",
            new=AsyncMock(side_effect=OSError("simulated Executor crash before process start")),
        ):
            with self.assertRaises(OSError):
                asyncio.run(self.broker._process_rpc(self._start_payload()))
        self.assertEqual(self.store.released, [(self.store.workspace, 1002)])

    def test_approval_timeout_releases_workspace_created_before_approval(self):
        with patch.object(
            self.broker.broker,
            "approve_workspace",
            new=AsyncMock(side_effect=TimeoutError("simulated approval timeout")),
        ):
            with self.assertRaises(TimeoutError):
                asyncio.run(self.broker._process_rpc(self._start_payload()))
        self.assertEqual(self.store.released, [(self.store.workspace, 1002)])

    def test_approval_rejection_releases_only_the_unstarted_workspace(self):
        with patch.object(
            self.broker.broker,
            "approve_workspace",
            new=AsyncMock(side_effect=PermissionError("approval rejected")),
        ):
            with self.assertRaises(PermissionError):
                asyncio.run(self.broker._process_rpc(self._start_payload()))
        self.assertEqual(self.store.released, [(self.store.workspace, 1002)])


if __name__ == "__main__":
    unittest.main()
