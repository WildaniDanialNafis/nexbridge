from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
import tempfile
import time
import unittest

from nexbridge_agent.workspace_process_identity import WorkspaceProcessIdentity
from nexbridge_agent.workspace_process_table import WorkspaceProcessTable


def _test_workspace_process_starter(*, workspace_fd: int, argv, environment):
    """Keep process-table unit tests host-independent while retaining Landlock."""
    command = [
        sys.executable,
        "-m",
        "nexbridge_agent.workspace_exec",
        str(workspace_fd),
        "--",
        *argv,
    ]
    child_environment = dict(environment)
    package_root = str(Path(__file__).resolve().parents[1])
    inherited = child_environment.get("PYTHONPATH", "")
    child_environment["PYTHONPATH"] = package_root + (os.pathsep + inherited if inherited else "")
    return subprocess.Popen(
        command,
        env=child_environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        close_fds=True,
        pass_fds=(workspace_fd,),
        start_new_session=True,
        bufsize=0,
    )


def identity(workspace_id: str = "workspace_123456789") -> WorkspaceProcessIdentity:
    return WorkspaceProcessIdentity(
        workspace_id=workspace_id,
        project_id="demo",
        snapshot_id="snapshot_123456789",
        snapshot_digest="a" * 64,
        source_generation="b" * 64,
    )


class WorkspaceProcessTableTests(unittest.TestCase):
    def setUp(self) -> None:
        from unittest.mock import patch

        self._starter_patch = patch(
            "nexbridge_agent.workspace_process_table.start_workspace_process",
            side_effect=_test_workspace_process_starter,
        )
        self._starter_patch.start()
        self.addCleanup(self._starter_patch.stop)

    def test_start_read_and_list_are_bound_to_workspace_identity(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            table = WorkspaceProcessTable()
            try:
                result = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "print('workspace-ok')"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1", "PYTHONPATH": os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))},
                )
            finally:
                os.close(fd)
            process_id = result["process_id"]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                current = table.read(process_id=process_id, identity=identity())
                if current["status"] != "running":
                    break
                time.sleep(0.01)
            self.assertEqual(current["status"], "completed")
            self.assertEqual(current["lines"][0]["line"], "workspace-ok")
            self.assertEqual(len(table.list(identity=identity())), 1)
            with self.assertRaises(PermissionError):
                table.read(process_id=process_id, identity=identity("workspace_987654321"))
            table.shutdown()

    def test_shutdown_joins_terminal_watcher_before_history_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            history_path = Path(root) / "workspace-processes.sqlite3"
            table = WorkspaceProcessTable(history_path=history_path)
            terminal_write_started = threading.Event()
            release_terminal_write = threading.Event()
            original_persist = table._persist_record
            delayed_once = False

            def delayed_persist(record):
                nonlocal delayed_once
                if record.status == "completed" and not delayed_once:
                    delayed_once = True
                    terminal_write_started.set()
                    if not release_terminal_write.wait(timeout=3):
                        raise TimeoutError("Test did not release terminal history write.")
                original_persist(record)

            table._persist_record = delayed_persist
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                started = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "print('terminal-write')"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
            finally:
                os.close(fd)

            self.assertTrue(terminal_write_started.wait(timeout=5))
            shutdown_thread = threading.Thread(target=table.shutdown)
            shutdown_thread.start()
            try:
                time.sleep(0.05)
                self.assertTrue(
                    shutdown_thread.is_alive(),
                    "shutdown must wait for a terminal watcher to finish its durable write.",
                )
            finally:
                release_terminal_write.set()
                shutdown_thread.join(timeout=5)
            self.assertFalse(shutdown_thread.is_alive())
            self.assertTrue(history_path.is_file())

    def test_process_table_has_no_project_path_or_cwd_arguments(self) -> None:
        self.assertNotIn("project_path", WorkspaceProcessTable.start.__annotations__)
        self.assertNotIn("cwd", WorkspaceProcessTable.start.__annotations__)


    def test_rejects_invalid_runtime_limits(self) -> None:
        for kwargs in (
            {"max_active": 0},
            {"max_active": 9},
            {"max_active": True},
            {"max_runtime_seconds": 0},
            {"max_runtime_seconds": 86401},
            {"max_runtime_seconds": True},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                WorkspaceProcessTable(**kwargs)

    def test_rejects_invalid_workspace_descriptor_before_spawn(self) -> None:
        table = WorkspaceProcessTable()
        with self.assertRaises(ValueError):
            table.start(
                identity=identity(),
                workspace_fd=-1,
                argv=["/usr/bin/true"],
                environment={"PATH": "/usr/bin"},
            )
        self.assertEqual(table.list(identity=identity()), [])
        table.shutdown()

    def test_output_ring_buffer_is_bounded_and_reports_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            table = WorkspaceProcessTable()
            try:
                started = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "for i in range(125): print(i)"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
            finally:
                os.close(fd)
            process_id = str(started["process_id"])
            deadline = time.monotonic() + 5
            result = table.read(process_id=process_id, identity=identity())
            while result["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.02)
                result = table.read(process_id=process_id, identity=identity())
            try:
                self.assertEqual(result["status"], "completed", f"exit_code={result['exit_code']} lines={result['lines']}")
                self.assertEqual(len(result["lines"]), 100)
                self.assertEqual(result["lines"][0]["sequence"], 26)
                self.assertEqual(result["lines"][-1]["sequence"], 125)
                self.assertTrue(table.read(
                    process_id=process_id, identity=identity(), after_sequence=0
                )["truncated"])
                self.assertEqual(
                    [item["line"] for item in table.read(
                        process_id=process_id, identity=identity(), after_sequence=124
                    )["lines"]],
                    ["124"],
                )
            finally:
                table.shutdown()

    def test_active_process_limit_rejects_additional_spawn(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            table = WorkspaceProcessTable(max_active=1)
            try:
                first = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "import time; time.sleep(10)"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
                with self.assertRaisesRegex(RuntimeError, "active limit"):
                    table.start(
                        identity=identity(),
                        workspace_fd=fd,
                        argv=["/usr/bin/true"],
                        environment={"PATH": "/usr/bin"},
                    )
                self.assertEqual(len(table.list(identity=identity())), 1)
                table.stop(
                    process_id=str(first["process_id"]),
                    identity=identity(),
                    grace_seconds=0.1,
                )
            finally:
                table.shutdown()
                os.close(fd)

    def test_oversized_output_line_is_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            table = WorkspaceProcessTable()
            try:
                started = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "print('x' * 20000); print('after')"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
            finally:
                os.close(fd)
            try:
                process_id = str(started["process_id"])
                deadline = time.monotonic() + 5
                result = table.read(process_id=process_id, identity=identity())
                while result["status"] == "running" and time.monotonic() < deadline:
                    time.sleep(0.02)
                    result = table.read(process_id=process_id, identity=identity())
                self.assertEqual(result["status"], "completed")
                self.assertEqual(len(result["lines"]), 2)
                line = result["lines"][0]["line"]
                self.assertLessEqual(len(line), 3020)
                self.assertTrue(line.endswith(" … [line truncated]"))
                self.assertEqual(result["lines"][1]["line"], "after")
            finally:
                table.shutdown()

    def test_read_cursor_and_workspace_ownership_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            table = WorkspaceProcessTable()
            try:
                started = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "import time; time.sleep(2)"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
            finally:
                os.close(fd)
            process_id = str(started["process_id"])
            try:
                with self.assertRaises(ValueError):
                    table.read(process_id=process_id, identity=identity(), after_sequence=-1)
                with self.assertRaises(PermissionError):
                    table.read(
                        process_id=process_id,
                        identity=identity("workspace_987654321"),
                    )
                self.assertEqual(table.list(identity=identity("workspace_987654321")), [])
            finally:
                table.stop(process_id=process_id, identity=identity())


    def test_running_process_is_recovered_as_interrupted_after_executor_restart(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / "workspace"
            state = Path(root) / "state"
            workspace.mkdir(mode=0o700)
            state.mkdir(mode=0o700)
            history = state / "workspace-processes.sqlite3"
            fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            first = WorkspaceProcessTable(history_path=history)
            try:
                started = first.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "import time; time.sleep(10)"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
            finally:
                os.close(fd)
            first.shutdown()
            recovered = WorkspaceProcessTable(history_path=history)
            try:
                result = recovered.read(process_id=str(started["process_id"]), identity=identity())
                self.assertEqual(result["status"], "interrupted")
                self.assertIsNone(result["exit_code"])
                self.assertEqual(len(recovered.list(identity=identity())), 1)
            finally:
                recovered.shutdown()

    def test_completed_process_output_and_status_survive_executor_restart(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / "workspace"
            state = Path(root) / "state"
            workspace.mkdir(mode=0o700)
            state.mkdir(mode=0o700)
            history = state / "workspace-processes.sqlite3"
            fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            first = WorkspaceProcessTable(history_path=history)
            try:
                started = first.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "print('persisted-output')"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
            finally:
                os.close(fd)
            deadline = time.monotonic() + 3
            result = first.read(process_id=str(started["process_id"]), identity=identity())
            while result["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
                result = first.read(process_id=str(started["process_id"]), identity=identity())
            self.assertEqual(result["status"], "completed")
            recovered = WorkspaceProcessTable(history_path=history)
            try:
                restored = recovered.read(process_id=str(started["process_id"]), identity=identity())
                self.assertEqual(restored["status"], "completed")
                self.assertEqual(restored["lines"][0]["line"], "persisted-output")
            finally:
                recovered.shutdown()
                first.shutdown()


if __name__ == "__main__":
    unittest.main()
