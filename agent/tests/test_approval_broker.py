import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from nexbridge_agent.approval_broker import OwnerApprovalBroker
from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority, WorkspaceApprovalRequest
from nexbridge_agent.project_store_client import BoundWorkspace, SnapshotScript

class OwnerApprovalBrokerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "sample-app"
        self.project.mkdir()
        (self.project / "package.json").write_text('{"scripts":{"build":"next build"}}')
        self.now = 1000.0
        self.signer = HMACGrantAuthority(b"s" * 32, "executor-boot-1", clock=lambda: self.now)
        self.verifier = HMACGrantAuthority(b"s" * 32, "executor-boot-1", clock=lambda: self.now)
        self.prompt = AsyncMock()
        self.prompt.approve.return_value = True
        self.broker = OwnerApprovalBroker(granted_root=self.root, granted_projects={"sample-app"}, prompt=self.prompt, authority=self.signer)
        self.snapshot_script = SnapshotScript(
            project_id="sample-app",
            snapshot_id="snapshot_identifier_123",
            digest="a" * 64,
            source_generation="e" * 64,
            file_count=1,
            total_bytes=128,
            script_name="build",
            script_body="next build",
            package_json_sha256=hashlib.sha256((self.project / "package.json").read_bytes()).hexdigest(),
        )

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_broker_displays_exact_argv_and_issues_internal_grant(self):
        argv = ["/usr/bin/npm", "run", "build"]
        grant = await self.broker.approve(request_id="broker-1", project_name="sample-app",
            operation="package_script", argv=argv, operator_email="owner@example.com",
            snapshot_script=self.snapshot_script)
        self.prompt.approve.assert_awaited_once()
        prompt_args = self.prompt.approve.await_args.kwargs
        self.assertEqual(prompt_args["project"], "sample-app")
        self.assertEqual(prompt_args["operation"], "package_script")
        self.assertIn('["/usr/bin/npm", "run", "build"]', prompt_args["command"])
        self.assertIn('package.json script (build) dari snapshot snapshot_identifier_123: "next build"', prompt_args["command"])
        self.assertIn("package.json SHA-256: ", prompt_args["command"])
        self.assertIn("approval fingerprint: ", prompt_args["command"])
        self.assertEqual(prompt_args["operator"], "owner@example.com (metadata remote; tidak diverifikasi broker)")
        request = ApprovalRequest.create(request_id="broker-1", project_path=self.project,
            granted_root=self.root, operation="package_script", argv=argv, working_directory=self.project,
            package_manifest_sha256=self.snapshot_script.package_json_sha256,
            snapshot_id=self.snapshot_script.snapshot_id,
            snapshot_digest=self.snapshot_script.digest,
            source_generation=self.snapshot_script.source_generation)
        self.assertTrue(self.verifier.consume(grant, request))

    async def test_package_script_prompt_escapes_terminal_control_sequences(self):
        script_body = "echo ok\n\x1b[2J"
        (self.project / "package.json").write_text(
            json.dumps({"scripts": {"build": script_body}})
        )
        await self.broker.approve(
            request_id="broker-terminal-safe",
            project_name="sample-app",
            operation="package_script",
            argv=["/usr/bin/npm", "run", "build"],
            snapshot_script=SnapshotScript(
                project_id="sample-app",
                snapshot_id="snapshot_identifier_456",
                digest="b" * 64,
                source_generation="f" * 64,
                file_count=1,
                total_bytes=128,
                script_name="build",
                script_body=script_body,
                package_json_sha256=hashlib.sha256((self.project / "package.json").read_bytes()).hexdigest(),
            ),
        )
        command = self.prompt.approve.await_args.kwargs["command"]
        self.assertNotIn("\x1b", command)
        self.assertIn("\\u001b", command)
        self.assertIn("\\n", command)

    async def test_package_script_requires_snapshot_context(self):
        with self.assertRaisesRegex(PermissionError, "immutable Project Store snapshot"):
            await self.broker.approve(
                request_id="broker-no-snapshot",
                project_name="sample-app",
                operation="package_script",
                argv=["/usr/bin/npm", "run", "build"],
            )
        self.prompt.approve.assert_not_awaited()

    async def test_executor_fingerprint_rejects_source_manifest_different_from_snapshot(self):
        snapshot_script = SnapshotScript(
            project_id="sample-app",
            snapshot_id="snapshot_identifier_789",
            digest="c" * 64,
            source_generation="9" * 64,
            file_count=1,
            total_bytes=128,
            script_name="build",
            script_body="snapshot-only script",
            package_json_sha256="d" * 64,
        )
        grant = await self.broker.approve(
            request_id="broker-snapshot-source-mismatch",
            project_name="sample-app",
            operation="package_script",
            argv=["/usr/bin/npm", "run", "build"],
            snapshot_script=snapshot_script,
        )
        executor_request = ApprovalRequest.create(
            request_id="broker-snapshot-source-mismatch",
            project_path=self.project,
            granted_root=self.root,
            operation="package_script",
            argv=["/usr/bin/npm", "run", "build"],
            working_directory=self.project,
            snapshot_id=snapshot_script.snapshot_id,
            snapshot_digest=snapshot_script.digest,
            source_generation=snapshot_script.source_generation,
        )
        self.assertFalse(self.verifier.consume(grant, executor_request))


    async def test_generic_command_prompt_escapes_terminal_control_sequences(self):
        await self.broker.approve(
            request_id="broker-generic-terminal-safe",
            project_name="sample-app",
            operation="bash_script",
            argv=["/bin/bash", "-c", "echo \x1b[31m"],
        )
        command = self.prompt.approve.await_args.kwargs["command"]
        self.assertNotIn("\x1b", command)
        self.assertIn("\\u001b", command)

    async def test_denial_does_not_issue_a_grant(self):
        self.prompt.approve.return_value = False
        with patch.object(self.signer, "issue", wraps=self.signer.issue) as issue:
            with self.assertRaisesRegex(PermissionError, "ditolak"):
                await self.broker.approve(request_id="broker-2", project_name="sample-app",
                    operation="bash_script", argv=["/bin/bash", "-c", "id"])
            issue.assert_not_called()

    async def test_broker_sanitizes_untrusted_operator_metadata(self):
        await self.broker.approve(request_id="broker-safe-label", project_name="sample-app",
            operation="package_script", argv=["/usr/bin/npm", "run", "build"],
            operator_email="admin@example.com\x1b[31m",
            snapshot_script=self.snapshot_script)
        label = self.prompt.approve.await_args.kwargs["operator"]
        self.assertNotIn("\x1b", label)
        self.assertIn("tidak diverifikasi broker", label)

    async def test_broker_rejects_project_without_explicit_grant(self):
        with self.assertRaisesRegex(PermissionError, "belum diberikan izin eksplisit"):
            await self.broker.approve(request_id="broker-4", project_name="other-app",
                operation="bash_script", argv=["/bin/bash", "-c", "id"])
        self.prompt.approve.assert_not_awaited()

    async def test_broker_rejects_invalid_project_before_prompt(self):
        with self.assertRaises(ValueError):
            await self.broker.approve(request_id="broker-3", project_name="../outside",
                operation="bash_script", argv=["/bin/bash", "-c", "id"])
        self.prompt.approve.assert_not_awaited()


    async def test_workspace_approval_issues_path_free_snapshot_bound_grant(self):
        workspace = BoundWorkspace(
            workspace_id="workspace_identifier_123",
            project_id="sample-app",
            snapshot_id=self.snapshot_script.snapshot_id,
            digest=self.snapshot_script.digest,
            source_generation=self.snapshot_script.source_generation,
            executor_uid=993,
        )
        argv = ["/usr/bin/npm", "run", "build"]
        grant = await self.broker.approve_workspace(
            request_id="workspace-approval-1",
            workspace=workspace,
            argv=argv,
            snapshot_script=self.snapshot_script,
        )
        prompt_args = self.prompt.approve.await_args.kwargs
        self.assertEqual(prompt_args["project"], "sample-app")
        self.assertIn("workspace ID: workspace_identifier_123", prompt_args["command"])
        self.assertNotIn(str(self.project), prompt_args["command"])
        request = WorkspaceApprovalRequest.create(
            request_id="workspace-approval-1",
            argv=argv,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            snapshot_digest=workspace.digest,
            source_generation=workspace.source_generation,
            workspace_id=workspace.workspace_id,
            package_manifest_sha256=self.snapshot_script.package_json_sha256,
        )
        self.assertTrue(self.verifier.consume(grant, request))

    async def test_workspace_approval_rejects_snapshot_identity_mismatch_before_prompt(self):
        workspace = BoundWorkspace(
            workspace_id="workspace_identifier_456",
            project_id="sample-app",
            snapshot_id="snapshot_identifier_other",
            digest=self.snapshot_script.digest,
            source_generation=self.snapshot_script.source_generation,
            executor_uid=993,
        )
        with self.assertRaisesRegex(PermissionError, "does not match"):
            await self.broker.approve_workspace(
                request_id="workspace-approval-mismatch",
                workspace=workspace,
                argv=["/usr/bin/npm", "run", "build"],
                snapshot_script=self.snapshot_script,
            )
        self.prompt.approve.assert_not_awaited()


    async def test_workspace_approval_rejects_non_package_manager_argv_before_prompt(self):
        workspace = BoundWorkspace(
            workspace_id="workspace_identifier_789",
            project_id="sample-app",
            snapshot_id=self.snapshot_script.snapshot_id,
            digest=self.snapshot_script.digest,
            source_generation=self.snapshot_script.source_generation,
            executor_uid=993,
        )
        with self.assertRaisesRegex(ValueError, "Argumen package script"):
            await self.broker.approve_workspace(
                request_id="workspace-approval-invalid-argv",
                workspace=workspace,
                argv=["/bin/bash", "-c", "build"],
                snapshot_script=self.snapshot_script,
            )
        self.prompt.approve.assert_not_awaited()

if __name__ == "__main__":
    unittest.main()
