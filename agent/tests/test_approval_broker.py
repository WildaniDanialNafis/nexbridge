import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from nexbridge_agent.approval_broker import OwnerApprovalBroker
from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority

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

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_broker_displays_exact_argv_and_issues_internal_grant(self):
        argv = ["/usr/bin/npm", "run", "build"]
        grant = await self.broker.approve(request_id="broker-1", project_name="sample-app",
            operation="package_script", argv=argv, operator_email="owner@example.com")
        self.prompt.approve.assert_awaited_once()
        prompt_args = self.prompt.approve.await_args.kwargs
        self.assertEqual(prompt_args["project"], "sample-app")
        self.assertEqual(prompt_args["operation"], "package_script")
        self.assertIn('["/usr/bin/npm", "run", "build"]', prompt_args["command"])
        self.assertIn('package.json script (build): "next build"', prompt_args["command"])
        self.assertIn("package.json SHA-256: ", prompt_args["command"])
        self.assertIn("project snapshot SHA-256: ", prompt_args["command"])
        self.assertIn("approval fingerprint: ", prompt_args["command"])
        self.assertEqual(prompt_args["operator"], "owner@example.com (metadata remote; tidak diverifikasi broker)")
        request = ApprovalRequest.create(request_id="broker-1", project_path=self.project,
            granted_root=self.root, operation="package_script", argv=argv, working_directory=self.project)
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
        )
        command = self.prompt.approve.await_args.kwargs["command"]
        self.assertNotIn("\x1b", command)
        self.assertIn("\\u001b", command)
        self.assertIn("\\n", command)

    async def test_generic_prompt_binds_full_project_snapshot_digest(self):
        await self.broker.approve(
            request_id="broker-snapshot",
            project_name="sample-app",
            operation="bash_script",
            argv=["/bin/bash", "--noprofile", "--norc", "-c", "printf safe"],
        )
        command = self.prompt.approve.await_args.kwargs["command"]
        self.assertIn("project snapshot SHA-256: ", command)
        self.assertEqual(len(command.split("project snapshot SHA-256: ", 1)[1]), 64)

    async def test_git_mutations_are_rejected_until_safe_workspace_export_exists(self):
        operations = (
            ("git_fetch", ["/usr/bin/git", "fetch", "--prune", "origin"]),
            ("git_pull", ["/usr/bin/git", "pull", "--ff-only", "origin", "main"]),
            ("git_push", ["/usr/bin/git", "push", "origin", "main"]),
            ("git_stage", ["/usr/bin/git", "add", "--all"]),
            ("git_commit", ["/usr/bin/git", "commit", "-m", "test"]),
            ("git_checkout", ["/usr/bin/git", "switch", "main"]),
        )
        for operation, argv in operations:
            with self.subTest(operation=operation), self.assertRaises(PermissionError):
                await self.broker.approve(
                    request_id=f"broker-{operation}",
                    project_name="sample-app",
                    operation=operation,
                    argv=argv,
                )
        self.prompt.approve.assert_not_awaited()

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
            operator_email="admin@example.com\x1b[31m")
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

if __name__ == "__main__":
    unittest.main()
