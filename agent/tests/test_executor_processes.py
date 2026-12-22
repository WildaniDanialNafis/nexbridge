import os
import sqlite3
from contextlib import closing
import sys
import tempfile
import time
import unittest
from pathlib import Path


SYSTEM_PYTHON = str(Path(sys.executable).resolve())

from nexbridge_agent.executor_processes import ExecutorProcessTable


def _test_command_builder(argv, _project, _environment):
    """Explicit unconfined launcher for isolated unit tests only."""
    return argv


class ExecutorProcessTableTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.project = Path(self.temp.name).resolve()
        (self.project / "package.json").write_text("{}")
        self.table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10, command_builder=_test_command_builder)
        self.environment = {"PATH": os.defpath, "HOME": str(self.project), "LANG": "C.UTF-8"}

    def tearDown(self):
        self.table.shutdown()
        self.temp.cleanup()

    def start(self, code):
        return self.table.start(
            project=self.project,
            argv=[SYSTEM_PYTHON, "-c", code],
            environment=self.environment,
        )

    def test_start_fails_closed_without_command_sandbox(self):
        table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10)
        try:
            with self.assertRaisesRegex(RuntimeError, "sandbox is not configured"):
                table.start(
                    project=self.project,
                    argv=[SYSTEM_PYTHON, "-c", "print('must-not-run')"],
                    environment=self.environment,
                )
        finally:
            table.shutdown()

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

    def test_completed_process_history_and_output_survive_table_restart(self):
        state = self.project / "executor-state"
        state.mkdir(mode=0o700)
        history = state / "process-history.sqlite3"
        table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10, command_builder=_test_command_builder, history_path=history)
        started = table.start(
            project=self.project,
            argv=[SYSTEM_PYTHON, "-c", "print('persisted-output')"],
            environment=self.environment,
            script="build",
            package_manager="npm",
        )
        deadline = time.monotonic() + 3
        result = table.read(process_id=started["process_id"], project=self.project)
        while result["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
            result = table.read(process_id=started["process_id"], project=self.project)
        self.assertEqual(result["status"], "completed")
        table.shutdown()

        recovered = ExecutorProcessTable(max_active=2, max_runtime_seconds=10, command_builder=_test_command_builder, history_path=history)
        try:
            records = recovered.list(project=self.project)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["process_id"], started["process_id"])
            self.assertEqual(records[0]["status"], "completed")
            self.assertEqual(records[0]["script"], "build")
            replay = recovered.read(process_id=started["process_id"], project=self.project)
            self.assertEqual([line["line"] for line in replay["lines"]], ["persisted-output"])
            self.assertEqual(replay["next_sequence"], 1)
        finally:
            recovered.shutdown()

        with closing(sqlite3.connect(history)) as database, database:
            database.execute(
                "UPDATE process_history SET status='running', exit_code=NULL WHERE process_id=?",
                (started["process_id"],),
            )
        after_interruption = ExecutorProcessTable(
            max_active=2, max_runtime_seconds=10, command_builder=_test_command_builder, history_path=history
        )
        try:
            interrupted = after_interruption.read(
                process_id=started["process_id"], project=self.project
            )
            self.assertEqual(interrupted["status"], "failed")
            self.assertEqual(interrupted["exit_code"], 255)
            self.assertIn(
                "Executor restarted",
                interrupted["lines"][-1]["line"],
            )
        finally:
            after_interruption.shutdown()

    def test_process_is_bound_to_its_project(self):
        started = self.start("import time; time.sleep(5)")
        other = Path(self.temp.name) / "other"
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


    def test_interrupted_process_restart_is_marked_failed_with_output(self):
        state = self.project / "executor-recovery-state"
        state.mkdir(mode=0o700)
        history = state / "process-history.sqlite3"
        table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10, command_builder=_test_command_builder, history_path=history)
        started = table.start(
            project=self.project,
            argv=[SYSTEM_PYTHON, "-c", "import time; print('recovery-output', flush=True); time.sleep(30)"],
            environment=self.environment,
        )
        deadline = time.monotonic() + 3
        result = table.read(process_id=started["process_id"], project=self.project)
        while not any(line["line"] == "recovery-output" for line in result["lines"]) and time.monotonic() < deadline:
            time.sleep(0.02)
            result = table.read(process_id=started["process_id"], project=self.project)
        self.assertIn("recovery-output", [line["line"] for line in result["lines"]])
        table.shutdown()

        with closing(sqlite3.connect(history)) as database, database:
            database.execute(
                "UPDATE process_history SET status='running', exit_code=NULL WHERE process_id=?",
                (started["process_id"],),
            )

        recovered = ExecutorProcessTable(max_active=2, max_runtime_seconds=10, command_builder=_test_command_builder, history_path=history)
        try:
            interrupted = recovered.read(process_id=started["process_id"], project=self.project)
            self.assertEqual(interrupted["status"], "failed")
            self.assertEqual(interrupted["exit_code"], 255)
            lines = [line["line"] for line in interrupted["lines"]]
            self.assertIn("recovery-output", lines)
            self.assertIn("Executor restarted; the previous managed process was interrupted.", lines[-1])
        finally:
            recovered.shutdown()

if __name__ == "__main__":
    unittest.main()
