from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nexbridge_agent.approval_protocol import (
    Ed25519GrantSigner,
    Ed25519GrantVerifier,
    WorkspaceApprovalRequest,
)
from nexbridge_agent.project_store_client import BoundWorkspace, ProjectStoreClient
from nexbridge_agent.workspace_package_controller import WorkspacePackageScriptController


class _RecordingProcessTable:
    def __init__(self) -> None:
        self.started: dict[str, object] | None = None
        self.unverified_scope = False

    def has_unverified_scope(self, *, identity) -> bool:
        return self.unverified_scope

    def start(self, **kwargs: object) -> dict[str, object]:
        descriptor = kwargs["workspace_fd"]
        os.fstat(descriptor)
        self.started = dict(kwargs)
        return {"process_id": "process_1234567890123456", "status": "running"}

    def read(self, **kwargs: object) -> dict[str, object]:
        return {"status": "completed"}

    def shutdown(self) -> None:
        return None


@unittest.skipIf(os.geteuid() == 0, "Executor controller requires a non-root identity")
class WorkspacePackageControllerTests(unittest.TestCase):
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
        self.argv = ["/usr/bin/npm", "run", "build"]
        self.raw_manifest = json.dumps({"scripts": {"build": "next build"}}).encode()
        private_key = Ed25519PrivateKey.from_private_bytes(b"x" * 32)
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.signer = Ed25519GrantSigner(b"x" * 32, "executor-test-instance")
        self.authority = Ed25519GrantVerifier(public_key, "executor-test-instance")
        self.table = _RecordingProcessTable()
        self.client = ProjectStoreClient(
            socket_path=Path("/tmp/nexbridge-project-store-test.sock"),
            expected_uid=self.uid,
        )
        self.controller = WorkspacePackageScriptController(
            project_store_client=self.client,
            executor_uid=self.uid,
            authority=self.authority,
            process_table=self.table,  # type: ignore[arg-type]
        )
        # Most controller unit tests isolate grant/workspace behavior; the
        # dedicated launcher tests cover the external system-manager preflight.
        self.controller._sandbox_verified = True

    def _approved_request(self, manifest: bytes | None = None) -> WorkspaceApprovalRequest:
        return WorkspaceApprovalRequest.create(
            request_id="request-workspace-001",
            argv=self.argv,
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            snapshot_digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            workspace_id=self.workspace.workspace_id,
            package_manifest_sha256=hashlib.sha256(
                self.raw_manifest if manifest is None else manifest
            ).hexdigest(),
        )

    def test_start_opens_only_bound_workspace_and_passes_path_free_identity(self) -> None:
        request = self._approved_request()
        grant = self.signer.issue(request)
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "package.json").write_bytes(self.raw_manifest)
            original_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            opened_fd: list[int] = []

            def open_workspace(_workspace: BoundWorkspace) -> int:
                descriptor = os.dup(original_fd)
                opened_fd.append(descriptor)
                return descriptor

            try:
                with patch.object(self.client, "open_workspace", side_effect=open_workspace):
                    result = self.controller.start(
                        workspace=self.workspace,
                        request=request,
                        grant=grant,
                        argv=self.argv,
                    )
            finally:
                os.close(original_fd)

        self.assertEqual(result["status"], "running")
        self.assertIsNotNone(self.table.started)
        assert self.table.started is not None
        identity = self.table.started["identity"]
        self.assertEqual(identity.workspace_id, self.workspace.workspace_id)
        self.assertNotIn("project_path", self.table.started)
        self.assertNotIn("cwd", self.table.started)
        with self.assertRaises(OSError):
            os.fstat(opened_fd[0])

    def test_start_failure_retains_workspace_when_scope_cleanup_is_unverified(self) -> None:
        request = self._approved_request()
        grant = self.signer.issue(request)
        self.table.unverified_scope = True
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "package.json").write_bytes(self.raw_manifest)
            original_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with (
                    patch.object(self.client, "open_workspace", return_value=os.dup(original_fd)),
                    patch.object(self.table, "start", side_effect=RuntimeError("scope stop failed")),
                    patch.object(self.client, "release_workspace") as release_workspace,
                ):
                    with self.assertRaisesRegex(RuntimeError, "workspace retained"):
                        self.controller.start(
                            workspace=self.workspace,
                            request=request,
                            grant=grant,
                            argv=self.argv,
                        )
                release_workspace.assert_not_called()
            finally:
                os.close(original_fd)

    def test_sandbox_preflight_failure_does_not_consume_approval_grant(self) -> None:
        request = self._approved_request()
        grant = self.signer.issue(request)
        self.controller._sandbox_verified = False
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "package.json").write_bytes(self.raw_manifest)
            original_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with (
                    patch.object(self.client, "open_workspace", return_value=os.dup(original_fd)),
                    patch(
                        "nexbridge_agent.workspace_package_controller.verify_workspace_sandbox",
                        side_effect=RuntimeError("system-manager policy rejected"),
                    ),
                ):
                    with self.assertRaisesRegex(RuntimeError, "policy rejected"):
                        self.controller.start(
                            workspace=self.workspace,
                            request=request,
                            grant=grant,
                            argv=self.argv,
                        )
            finally:
                os.close(original_fd)
        self.assertTrue(self.authority.consume(grant, request))
        self.assertIsNone(self.table.started)

    def test_workspace_descriptor_owner_is_project_store_not_executor(self) -> None:
        request = self._approved_request()
        grant = self.signer.issue(request)
        project_store_uid = self.uid + 1
        self.client.expected_uid = project_store_uid
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "package.json").write_bytes(self.raw_manifest)
            original_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            opened_fd: list[int] = []

            def open_workspace(_workspace: BoundWorkspace) -> int:
                descriptor = os.dup(original_fd)
                opened_fd.append(descriptor)
                return descriptor

            original_fstat = os.fstat

            def fstat_with_project_store_owner(descriptor: int):
                result = original_fstat(descriptor)
                if opened_fd and descriptor == opened_fd[0]:
                    values = list(result)
                    values[4] = project_store_uid
                    return os.stat_result(values)
                return result

            try:
                with (
                    patch.object(self.client, "open_workspace", side_effect=open_workspace),
                    patch("nexbridge_agent.workspace_package_controller.os.fstat", side_effect=fstat_with_project_store_owner),
                ):
                    result = self.controller.start(
                        workspace=self.workspace,
                        request=request,
                        grant=grant,
                        argv=self.argv,
                    )
            finally:
                os.close(original_fd)

        self.assertEqual(result["status"], "running")
        self.assertIsNotNone(self.table.started)
        self.assertEqual(len(opened_fd), 1)
        with self.assertRaises(OSError):
            os.fstat(opened_fd[0])

    def test_one_shot_git_verifies_scope_empty_before_returning(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            stopped_workspace_identity: list[tuple[int, int]] = []

            def stop_scope(workspace_fd: int, *, process_id: str, grace_seconds: float) -> None:
                info = os.fstat(workspace_fd)
                stopped_workspace_identity.append((info.st_dev, info.st_ino))
                self.assertNotEqual(process_id, "operation_1234567890")
                self.assertEqual(grace_seconds, 0)

            try:
                with (
                    patch.object(self.client, "open_workspace", side_effect=lambda _workspace: os.dup(descriptor)),
                    patch("nexbridge_agent.workspace_package_controller.shutil.which", return_value="/usr/bin/git"),
                    patch("nexbridge_agent.workspace_package_controller.workspace_launcher_argv", return_value=["/usr/bin/sudo", "-n", "/helper"]),
                    patch("nexbridge_agent.workspace_package_controller.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"git output", b"")),
                    patch("nexbridge_agent.workspace_package_controller.stop_workspace_scope", side_effect=stop_scope) as stop_scope_mock,
                ):
                    result = self.controller._run_workspace_git(
                        workspace=self.workspace,
                        process_id="operation_1234567890",
                        argv=["status", "--short"],
                    )
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["output"], "git output")
                stop_scope_mock.assert_called_once()
                self.assertEqual(len(stopped_workspace_identity), 1)
                self.assertEqual(
                    stopped_workspace_identity[0],
                    (os.fstat(descriptor).st_dev, os.fstat(descriptor).st_ino),
                )
            finally:
                os.close(descriptor)
    def test_manifest_change_rejects_before_consuming_grant(self) -> None:
        request = self._approved_request()
        grant = self.signer.issue(request)
        with tempfile.TemporaryDirectory() as root:
            manifest = Path(root) / "package.json"
            manifest.write_bytes(self.raw_manifest)
            original_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                manifest.write_text('{"scripts":{"build":"changed"}}', encoding="utf-8")
                with patch.object(self.client, "open_workspace", return_value=os.dup(original_fd)):
                    with self.assertRaises(PermissionError):
                        self.controller.start(
                            workspace=self.workspace,
                            request=request,
                            grant=grant,
                            argv=self.argv,
                        )
            finally:
                os.close(original_fd)
        self.assertTrue(self.authority.consume(grant, request))
        self.assertIsNone(self.table.started)


    def test_special_package_manifest_is_rejected_without_blocking_or_consuming_grant(self) -> None:
        request = self._approved_request()
        grant = self.signer.issue(request)
        with tempfile.TemporaryDirectory() as root:
            os.mkfifo(Path(root) / "package.json")
            original_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(self.client, "open_workspace", return_value=os.dup(original_fd)):
                    with self.assertRaises(PermissionError):
                        self.controller.start(
                            workspace=self.workspace,
                            request=request,
                            grant=grant,
                            argv=self.argv,
                        )
            finally:
                os.close(original_fd)
        self.assertTrue(self.authority.consume(grant, request))
        self.assertIsNone(self.table.started)

    def test_workspace_identity_mismatch_is_rejected_before_open(self) -> None:
        request = self._approved_request()
        grant = self.signer.issue(request)
        other = BoundWorkspace(
            workspace_id="workspace_987654321",
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            executor_uid=self.uid,
        )
        with patch.object(self.client, "open_workspace") as open_workspace:
            with self.assertRaises(PermissionError):
                self.controller.start(
                    workspace=other,
                    request=request,
                    grant=grant,
                    argv=self.argv,
                )
        open_workspace.assert_not_called()


if __name__ == "__main__":
    unittest.main()
