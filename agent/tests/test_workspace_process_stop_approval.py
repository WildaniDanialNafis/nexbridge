import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from nexbridge_agent.approval_broker import OwnerApprovalBroker
from nexbridge_agent.approval_protocol import HMACGrantAuthority, WorkspaceApprovalRequest
from nexbridge_agent.project_store_client import BoundWorkspace


class WorkspaceProcessStopApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = 1000.0
        self.signer = HMACGrantAuthority(b"s" * 32, "executor-instance-" + "a" * 32, clock=lambda: self.now)
        self.verifier = HMACGrantAuthority(b"s" * 32, "executor-instance-" + "a" * 32, clock=lambda: self.now)
        self.prompt = AsyncMock()
        self.prompt.approve.return_value = True
        self.broker = OwnerApprovalBroker(
            granted_root=self.root,
            granted_projects={"sample-app"},
            prompt=self.prompt,
            authority=self.signer,
        )
        self.workspace = BoundWorkspace(
            workspace_id="workspace_identifier_01",
            project_id="sample-app",
            snapshot_id="snapshot_identifier_01",
            digest="a" * 64,
            source_generation="b" * 64,
            executor_uid=1002,
        )

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_stop_grant_is_bound_to_workspace_and_exact_process(self):
        grant = await self.broker.approve_workspace_process_stop(
            request_id="stop-request-001",
            workspace=self.workspace,
            process_id="process_identifier_01",
            operator_email="owner@example.com",
        )
        self.prompt.approve.assert_awaited_once()
        prompt = self.prompt.approve.await_args.kwargs
        self.assertEqual(prompt["operation"], "stop_process")
        self.assertIn("workspace ID: workspace_identifier_01", prompt["command"])
        self.assertIn("process_identifier_01", prompt["command"])
        request = WorkspaceApprovalRequest.create_process_stop(
            request_id="stop-request-001",
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            snapshot_digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            workspace_id=self.workspace.workspace_id,
            process_id="process_identifier_01",
        )
        self.assertTrue(self.verifier.consume(grant, request))
        self.assertFalse(self.verifier.consume(grant, request))

    async def test_stop_grant_cannot_be_replayed_for_another_process(self):
        grant = await self.broker.approve_workspace_process_stop(
            request_id="stop-request-002",
            workspace=self.workspace,
            process_id="process_identifier_01",
        )
        changed = WorkspaceApprovalRequest.create_process_stop(
            request_id="stop-request-002",
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            snapshot_digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            workspace_id=self.workspace.workspace_id,
            process_id="process_identifier_02",
        )
        self.assertFalse(self.verifier.consume(grant, changed))

    async def test_stop_grant_rejects_workspace_outside_broker_allowlist(self):
        outside = BoundWorkspace(
            workspace_id=self.workspace.workspace_id,
            project_id="not-granted",
            snapshot_id=self.workspace.snapshot_id,
            digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            executor_uid=self.workspace.executor_uid,
        )
        with self.assertRaises(PermissionError):
            await self.broker.approve_workspace_process_stop(
                request_id="stop-request-003",
                workspace=outside,
                process_id="process_identifier_01",
            )
        self.prompt.approve.assert_not_awaited()

    async def test_stop_request_rejects_invalid_process_identity(self):
        with self.assertRaises(ValueError):
            WorkspaceApprovalRequest.create_process_stop(
                request_id="stop-request-004",
                project_id=self.workspace.project_id,
                snapshot_id=self.workspace.snapshot_id,
                snapshot_digest=self.workspace.digest,
                source_generation=self.workspace.source_generation,
                workspace_id=self.workspace.workspace_id,
                process_id="../another-process",
            )


if __name__ == "__main__":
    unittest.main()
