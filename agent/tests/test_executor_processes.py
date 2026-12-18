import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from nexbridge_agent.executor_processes import ExecutorProcessTable


class ExecutorProcessTableTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}")
        self.snapshot = self.root / "snapshot"
        self.snapshot.mkdir(mode=0o700)
        self.runtime_paths = [
            path.resolve(strict=True)
            for path in (
                Path("/usr"),
                Path("/lib"),
                Path("/lib64"),
                Path("/etc/ssl/certs"),
                Path(sys.prefix),
                Path(sys.base_prefix),
            )
            if path.exists()
        ]
        self.runtime_executables = [Path(sys.executable).resolve(strict=True)]
        self.runtime_files = [
            path.resolve(strict=True)
            for path in (
                Path("/etc/ld.so.cache"),
                Path("/etc/nsswitch.conf"),
                Path("/etc/passwd"),
                Path("/etc/group"),
                Path("/etc/hosts"),
                Path("/etc/resolv.conf"),
                Path("/etc/gai.conf"),
                Path("/etc/hostname"),
                Path("/etc/localtime"),
            )
            if path.exists() and path.is_file()
        ]
        self.launcher_cwd = Path(__file__).resolve().parent.parent
        self.workspace_counter = 0
        self.table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10)

    def tearDown(self):
        self.table.shutdown()
        self.temp.cleanup()

    def start(self, code):
        self.workspace_counter += 1
        workspace = self.root / f"workspace-{self.workspace_counter}"
        workspace.mkdir(mode=0o700)
        environment = {
            "PATH": os.defpath,
            "HOME": str(workspace),
            "TMPDIR": str(workspace),
            "LANG": "C.UTF-8",
        }
        launcher_argv = [
            sys.executable,
            "-m",
            "nexbridge_agent.landlock_launcher",
            "--snapshot",
            str(self.snapshot),
            "--workspace",
            str(workspace),
        ]
        for runtime_path in self.runtime_paths:
            launcher_argv.extend(["--runtime", str(runtime_path)])
        for runtime_file in self.runtime_files:
            launcher_argv.extend(["--runtime-file", str(runtime_file)])
        for runtime_executable in self.runtime_executables:
            launcher_argv.extend(["--runtime-executable", str(runtime_executable)])
        launcher_argv.extend(["--", sys.executable, "-c", code])
        return self.table.start(
            project=self.project,
            argv=[sys.executable, "-c", code],
            environment=environment,
            working_directory=workspace,
            launcher_argv=launcher_argv,
            launcher_cwd=self.launcher_cwd,
            cleanup_path=workspace,
        )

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
        other = self.root / "other"
        other.mkdir()
        with self.assertRaises(PermissionError):
            self.table.read(process_id=started["process_id"], project=other)
        self.table.stop(process_id=started["process_id"], project=self.project)

    def test_stop_terminates_process_group(self):
        started = self.start("import time; print('started', flush=True); time.sleep(30)")
        stopped = self.table.stop(process_id=started["process_id"], project=self.project)
        self.assertEqual(stopped["status"], "stopped")
        self.assertIsNotNone(stopped["exit_code"])

    def test_rejects_active_process_over_limit(self):
        self.start("import time; time.sleep(5)")
        self.start("import time; time.sleep(5)")
        with self.assertRaises(RuntimeError):
            self.start("print('third')")

    def test_rejects_invalid_cursor(self):
        started = self.start("print('cursor')")
        with self.assertRaises(ValueError):
            self.table.read(process_id=started["process_id"], project=self.project, after_sequence=-1)


if __name__ == "__main__":
    unittest.main()
