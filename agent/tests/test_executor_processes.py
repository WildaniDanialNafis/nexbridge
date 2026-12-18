import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from nexbridge_agent.executor_processes import ExecutorProcessTable
from nexbridge_agent.landlock_sandbox import (
    LandlockError,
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
class ExecutorProcessTableTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "projects" / "demo"
        self.project.mkdir(parents=True)
        (self.project / "package.json").write_text("{}")
        self.store = ProjectSnapshotStore(
            snapshot_root=self.root / "snapshots",
            workspace_root=self.root / "workspaces",
        )
        self.table = ExecutorProcessTable(cleanup_workspace=self.store.cleanup_workspace)
        self.application_root = Path(__file__).resolve().parents[1]

    def tearDown(self):
        self.table.shutdown()
        self.temp.cleanup()

    def start(self, code):
        digest = compute_project_snapshot_sha256(self.project)
        prepared = self.store.prepare(project=self.project, expected_sha256=digest)
        launch = launcher_argv(
            snapshot_path=prepared.snapshot_path,
            workspace_path=prepared.workspace_path,
            argv=["/usr/bin/python3", "-c", code],
            python=sys.executable,
            application_root=self.application_root,
        )
        try:
            return self.table.start(
                project=self.project,
                workspace_id=prepared.workspace_id,
                workspace=prepared.workspace_path,
                snapshot_sha256=digest,
                argv=launch,
                environment=launcher_environment(
                    prepared.workspace_path,
                    application_root=self.application_root,
                ),
            )
        except Exception:
            self.store.cleanup_workspace(prepared.workspace_id)
            raise

    def test_starts_and_captures_bounded_sequence_output(self):
        started = self.start("print('hello-executor')")
        deadline = time.monotonic() + 3
        result = self.table.read(process_id=started["process_id"], project=self.project)
        while result["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
            result = self.table.read(process_id=started["process_id"], project=self.project)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([item["line"] for item in result["lines"]], ["hello-executor"])
        self.assertGreater(result["next_sequence"], 0)

    def test_process_is_bound_to_its_project(self):
        started = self.start("import time; time.sleep(5)")
        other = self.root / "projects" / "other"
        other.mkdir()
        (other / "package.json").write_text("{}")
        with self.assertRaises(PermissionError):
            self.table.read(process_id=started["process_id"], project=other)
        self.table.stop(process_id=started["process_id"], project=self.project)

    def test_stop_terminates_process_group(self):
        started = self.start("import time; print('started', flush=True); time.sleep(30)")
        stopped = self.table.stop(process_id=started["process_id"], project=self.project)
        self.assertEqual(stopped["status"], "stopped")
        self.assertIsNotNone(stopped["exit_code"])

    def test_rejects_active_process_over_limit(self):
        self.table.max_active = 2
        self.start("import time; time.sleep(5)")
        self.start("import time; time.sleep(5)")
        with self.assertRaises(RuntimeError):
            self.start("print('third')")

    def test_rejects_invalid_cursor(self):
        started = self.start("import time; time.sleep(1)")
        with self.assertRaises(ValueError):
            self.table.read(process_id=started["process_id"], project=self.project, after_sequence=-1)
        self.table.stop(process_id=started["process_id"], project=self.project)


if __name__ == "__main__":
    unittest.main()
