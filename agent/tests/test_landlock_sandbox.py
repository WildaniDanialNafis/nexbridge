import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.landlock_sandbox import (
    LandlockError,
    apply_execution_landlock,
    landlock_abi_version,
    launcher_argv,
    launcher_environment,
)
from nexbridge_agent.project_snapshot import ProjectSnapshotStore, compute_project_snapshot_sha256


def _landlock_supported() -> bool:
    try:
        return landlock_abi_version() >= 6
    except LandlockError:
        return False


@unittest.skipUnless(_landlock_supported(), "Landlock ABI 6 is required for Linux integration tests")
class LandlockExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.projects = self.root / "projects"
        self.project = self.projects / "alpha"
        self.sibling = self.projects / "beta"
        self.project.mkdir(parents=True)
        self.sibling.mkdir()
        (self.project / "package.json").write_text("{}")
        (self.project / "secret.txt").write_text("approved-project-secret")
        (self.sibling / "package.json").write_text("{}")
        (self.sibling / "secret.txt").write_text("sibling-project-secret")
        self.store = ProjectSnapshotStore(
            snapshot_root=self.root / "snapshots",
            workspace_root=self.root / "workspaces",
        )
        self.application_root = Path(__file__).resolve().parents[1]

    def tearDown(self):
        self.temp.cleanup()

    def run_sandbox(self, code):
        digest = compute_project_snapshot_sha256(self.project)
        prepared = self.store.prepare(project=self.project, expected_sha256=digest)
        argv = launcher_argv(
            snapshot_path=prepared.snapshot_path,
            workspace_path=prepared.workspace_path,
            argv=[sys.executable, "-c", code],
            python=sys.executable,
            application_root=self.application_root,
        )
        try:
            return subprocess.run(
                argv,
                cwd=prepared.workspace_path,
                env=launcher_environment(
                    prepared.workspace_path,
                    application_root=self.application_root,
                ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                close_fds=True,
                timeout=10,
                check=False,
            ), prepared
        except Exception:
            self.store.cleanup_workspace(prepared.workspace_id)
            raise

    def test_child_can_read_workspace_but_not_source_sibling_or_snapshot_writes(self):
        code = f"""
from pathlib import Path
import json
source = Path({str("/placeholder")!r})
sibling = Path({str("/placeholder")!r})
result = {{"workspace": Path("secret.txt").read_text()}}
blocked_reads = 0
blocked_writes = 0
for path in (source, sibling):
    try:
        path.read_text()
    except (PermissionError, OSError):
        blocked_reads += 1
    try:
        path.write_text("tampered")
    except (PermissionError, OSError):
        blocked_writes += 1
Path("workspace-write.txt").write_text("allowed")
result["blocked_reads"] = blocked_reads
result["blocked_writes"] = blocked_writes
print(json.dumps(result, sort_keys=True))
""".replace(
            {str("/placeholder")!r},
            {str(self.project / "secret.txt")!r},
        )
        code = code.replace(
            {str("/placeholder")!r},
            {str(self.sibling / "secret.txt")!r},
        )
        result, prepared = self.run_sandbox(code)
        try:
            self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", errors="replace"))
            self.assertIn("approved-project-secret", result.stdout.decode())
            self.assertIn('"blocked_reads": 2', result.stdout.decode())
            self.assertIn('"blocked_writes": 2', result.stdout.decode())
            self.assertTrue((prepared.workspace_path / "workspace-write.txt").is_file())
            self.assertFalse((self.project / "workspace-write.txt").exists())
        finally:
            self.store.cleanup_workspace(prepared.workspace_id)

    def test_snapshot_is_read_only_to_child(self):
        digest = compute_project_snapshot_sha256(self.project)
        prepared = self.store.prepare(project=self.project, expected_sha256=digest)
        code = (
            "from pathlib import Path; "
            f"Path({str(prepared.snapshot_path / 'secret.txt')!r}).write_text('tampered')"
        )
        argv = launcher_argv(
            snapshot_path=prepared.snapshot_path,
            workspace_path=prepared.workspace_path,
            argv=[sys.executable, "-c", code],
            python=sys.executable,
            application_root=self.application_root,
        )
        try:
            result = subprocess.run(
                argv,
                cwd=prepared.workspace_path,
                env=launcher_environment(prepared.workspace_path, application_root=self.application_root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                close_fds=True,
                timeout=10,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((prepared.snapshot_path / "secret.txt").read_text(), "approved-project-secret")
        finally:
            self.store.cleanup_workspace(prepared.workspace_id)

    def test_socket_creation_is_denied_to_project_code(self):
        result, prepared = self.run_sandbox(
            "import socket\\n"
            "try:\\n"
            "    socket.socket()\\n"
            "    print('unexpected')\\n"
            "except PermissionError:\\n"
            "    print('socket-denied')\\n"
        )
        try:
            self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", errors="replace"))
            self.assertIn("socket-denied", result.stdout.decode())
        finally:
            self.store.cleanup_workspace(prepared.workspace_id)

    def test_unsupported_landlock_abi_fails_closed(self):
        with patch("nexbridge_agent.landlock_sandbox.landlock_abi_version", return_value=5):
            with self.assertRaises(LandlockError):
                apply_execution_landlock(
                    snapshot_path=self.project,
                    workspace_path=self.sibling,
                )


if __name__ == "__main__":
    unittest.main()
