from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nexbridge_agent.approval_protocol import Ed25519GrantSigner, Ed25519GrantVerifier, WorkspaceApprovalRequest
from nexbridge_agent.project_store_client import BoundWorkspace, ProjectStoreClient
from nexbridge_agent.workspace_package_controller import WorkspacePackageScriptController


class _ProcessTable:
    def __init__(self) -> None:
        self.read_call = None
        self.list_call = None
        self.stop_call = None

    def read(self, **kwargs):
        self.read_call = kwargs
        return {"process_id": kwargs["process_id"], "status": "running", "lines": []}

    def list(self, **kwargs):
        self.list_call = kwargs
        return []

    def stop(self, **kwargs):
        self.stop_call = kwargs
        return {"process_id": kwargs["process_id"], "status": "stopped"}

    def shutdown(self):
        pass


@unittest.skipIf(os.geteuid() == 0, "Executor controller requires a non-root identity")
class WorkspaceProcessLifecycleControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.uid = os.geteuid()
        self.workspace = BoundWorkspace(
            workspace_id="workspace_123456789",
            project_id="demo",
            snapshot_id="snapshot_123456789",
            digest="a" * 64,
            source_generation="b" * 64,
            executor_uid=self.uid,
        )
        private = Ed25519PrivateKey.from_private_bytes(b"z" * 32)
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.signer = Ed25519GrantSigner(b"z" * 32, "executor-lifecycle-test")
        self.verifier = Ed25519GrantVerifier(public, "executor-lifecycle-test")
        self.client = ProjectStoreClient(
            socket_path=Path("/tmp/nexbridge-project-store-lifecycle-test.sock"),
            expected_uid=self.uid,
        )
        self.table = _ProcessTable()
        self.controller = WorkspacePackageScriptController(
            project_store_client=self.client,
            executor_uid=self.uid,
            authority=self.verifier,
            process_table=self.table,  # type: ignore[arg-type]
        )
        self.temp = tempfile.TemporaryDirectory()
        self.root_fd = os.open(self.temp.name, os.O_RDONLY | os.O_DIRECTORY)
        self.opened: list[int] = []

    def tearDown(self) -> None:
        os.close(self.root_fd)
        self.temp.cleanup()

    def _open_workspace(self, workspace: BoundWorkspace) -> int:
        # Model Project Store's persisted workspace-record authorization.
        if workspace != self.workspace:
            raise PermissionError("Workspace identity is not present in the Project Store.")
        descriptor = os.dup(self.root_fd)
        self.opened.append(descriptor)
        return descriptor

    def test_read_and_list_require_live_project_store_workspace_binding(self) -> None:
        with patch.object(self.client, "open_workspace", side_effect=self._open_workspace):
            result = self.controller.read_process(
                workspace=self.workspace,
                process_id="process_1234567890123456",
                after_sequence=3,
            )
            listed = self.controller.list_processes(workspace=self.workspace)

        self.assertEqual(result["status"], "running")
        self.assertEqual(self.table.read_call["after_sequence"], 3)
        self.assertEqual(self.table.list_call["identity"].workspace_id, self.workspace.workspace_id)
        self.assertEqual(len(self.opened), 3)
        for descriptor in self.opened:
            with self.assertRaises(OSError):
                os.fstat(descriptor)

    def test_stop_consumes_one_time_grant_for_exact_workspace_and_process(self) -> None:
        process_id = "process_1234567890123456"
        request = WorkspaceApprovalRequest.create_process_stop(
            request_id="stop-request-001",
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            snapshot_digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            workspace_id=self.workspace.workspace_id,
            process_id=process_id,
        )
        grant = self.signer.issue(request)
        with (
            patch.object(self.client, "open_workspace", side_effect=self._open_workspace),
            patch.object(self.client, "publication_status", return_value={"publication_status": "not_found"}),
            patch.object(self.client, "publish_workspace", return_value={"publication_status": "published"}),
        ):
            result = self.controller.stop_process(
                workspace=self.workspace, process_id=process_id, request=request, grant=grant
            )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(self.table.stop_call["identity"].workspace_id, self.workspace.workspace_id)
        self.assertFalse(self.verifier.consume(grant, request))

    def test_stop_grant_cannot_be_reused_for_another_process(self) -> None:
        process_id = "process_1234567890123456"
        request = WorkspaceApprovalRequest.create_process_stop(
            request_id="stop-request-002",
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            snapshot_digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            workspace_id=self.workspace.workspace_id,
            process_id=process_id,
        )
        grant = self.signer.issue(request)
        with patch.object(self.client, "open_workspace", side_effect=self._open_workspace):
            with self.assertRaises(PermissionError):
                self.controller.stop_process(
                    workspace=self.workspace,
                    process_id="process_6543210987654321",
                    request=request,
                    grant=grant,
                )
        self.assertTrue(self.verifier.consume(grant, request))
        self.assertIsNone(self.table.stop_call)

    def test_process_read_rejects_another_workspace_identity(self) -> None:
        other = BoundWorkspace(
            workspace_id="workspace_987654321",
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            executor_uid=self.uid,
        )
        with patch.object(self.client, "open_workspace", side_effect=self._open_workspace):
            with self.assertRaises(PermissionError):
                self.controller.read_process(
                    workspace=other, process_id="process_1234567890123456"
                )
        self.assertIsNone(self.table.read_call)
