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


def _test_workspace_process_starter(*, workspace_fd: int, argv, environment, process_id: str):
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

    def test_persist_acquires_database_lock_before_record_lock(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            history_path = Path(root) / "workspace-processes.sqlite3"
            table = WorkspaceProcessTable(history_path=history_path)
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                started = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "import time; time.sleep(10)"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                )
            finally:
                os.close(fd)

            record = table._records[str(started["process_id"])]
            original_lock = record.lock
            record_lock_acquired = threading.Event()

            class ObservedLock:
                def __enter__(self):
                    record_lock_acquired.set()
                    original_lock.acquire()
                    return self

                def __exit__(self, exc_type, exc_value, traceback):
                    original_lock.release()

            record.lock = ObservedLock()
            errors = []

            def persist():
                try:
                    table._persist_record(record)
                except Exception as exc:
                    errors.append(exc)

            worker = threading.Thread(target=persist)
            try:
                with table._db_lock:
                    worker.start()
                    self.assertFalse(
                        record_lock_acquired.wait(timeout=0.2),
                        "_persist_record acquired record.lock before _db_lock.",
                    )

                worker.join(timeout=5)
                self.assertFalse(worker.is_alive(), "Persistence worker did not finish.")
                self.assertEqual(errors, [])
                self.assertTrue(record_lock_acquired.is_set())
            finally:
                if worker.is_alive():
                    worker.join(timeout=5)
                record.lock = original_lock
                table.shutdown()

    def test_watcher_handles_terminal_history_write_failure(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as root:
            history_path = Path(root) / "workspace-processes.sqlite3"
            table = WorkspaceProcessTable(history_path=history_path)
            original_persist = table._persist_record
            unhandled: list[object] = []

            def fail_terminal_persist(record):
                if record.status in {"completed", "failed", "stopped"}:
                    raise RuntimeError("injected history write failure")
                original_persist(record)

            def capture_unhandled(args):
                unhandled.append(args)

            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(
                    table,
                    "_persist_record",
                    side_effect=fail_terminal_persist,
                ), patch(
                    "threading.excepthook",
                    new=capture_unhandled,
                ):
                    started = table.start(
                        identity=identity(),
                        workspace_fd=fd,
                        argv=["/usr/bin/python3", "-c", "print('watcher-terminal')"],
                        environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                    )
                    record = table._records[str(started["process_id"])]
                    self.assertIsNotNone(record.watcher)
                    record.watcher.join(timeout=5)
                    self.assertFalse(record.watcher.is_alive())
                    self.assertEqual(record.status, "completed")
                    self.assertEqual(record.exit_code, 0)
                    self.assertEqual(unhandled, [])
            finally:
                os.close(fd)
                table.shutdown()

    def test_watcher_survives_terminal_history_write_failure(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as root:
            history_path = Path(root) / "workspace-processes.sqlite3"
            table = WorkspaceProcessTable(history_path=history_path)
            original_persist = table._persist_record

            def fail_terminal_persist(record):
                if record.status in {"completed", "failed", "stopped"}:
                    raise RuntimeError("injected history write failure")
                original_persist(record)

            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(
                    table,
                    "_persist_record",
                    side_effect=fail_terminal_persist,
                ):
                    started = table.start(
                        identity=identity(),
                        workspace_fd=fd,
                        argv=["/usr/bin/python3", "-c", "print('watcher-terminal')"],
                        environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                    )
            finally:
                os.close(fd)

            record = table._records[str(started["process_id"])]
            try:
                self.assertIsNotNone(record.watcher)
                record.watcher.join(timeout=5)
                self.assertFalse(record.watcher.is_alive())
                self.assertEqual(record.status, "completed")
                self.assertEqual(record.exit_code, 0)
            finally:
                table.shutdown()

    def test_watcher_bounds_wait_when_timeout_signal_fails(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeProcess:
            returncode = None
            calls = 0

            def wait(self, timeout=None):
                self.calls += 1
                if self.calls == 1:
                    raise subprocess.TimeoutExpired("fake-process", timeout)
                self.returncode = 0
                return 0

            def poll(self):
                return self.returncode

        process = FakeProcess()
        record = SimpleNamespace(
            process=process,
            deadline=0.0,
            reader=None,
            lock=threading.Lock(),
            status="running",
            stop_requested=False,
            exit_code=None,
        )
        table = WorkspaceProcessTable()

        with patch.object(
            table,
            "_signal_group",
            side_effect=PermissionError("injected SIGKILL failure"),
        ), patch.object(table, "_persist_record") as persist:
            table._watch(record)

        self.assertEqual(process.calls, 2)
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.exit_code, 0)
        persist.assert_called_once_with(record)

    def test_signal_group_ignores_only_missing_process(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        import signal

        record = SimpleNamespace(pid=12345)
        table = WorkspaceProcessTable()

        with patch(
            "nexbridge_agent.workspace_process_table.os.killpg",
            side_effect=ProcessLookupError,
        ):
            table._signal_group(record, signal.SIGTERM)

        with patch(
            "nexbridge_agent.workspace_process_table.os.killpg",
            side_effect=PermissionError("injected permission failure"),
        ):
            with self.assertRaises(PermissionError):
                table._signal_group(record, signal.SIGTERM)

    def test_reader_marks_failed_when_signal_delivery_fails(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        class BrokenStream:
            closed = False

            def read(self, size: int) -> bytes:
                raise OSError("injected reader failure")

            def close(self) -> None:
                self.closed = True

        stream = BrokenStream()
        record = SimpleNamespace(
            process=SimpleNamespace(stdout=stream),
            lock=threading.Lock(),
            status="running",
        )
        table = WorkspaceProcessTable()

        with patch.object(
            table,
            "_signal_group",
            side_effect=PermissionError("injected signal failure"),
        ), patch.object(table, "_persist_record") as persist:
            table._drain(record)

        self.assertEqual(record.status, "failed")
        self.assertTrue(stream.closed)
        persist.assert_called_once_with(record)

    def test_stop_continues_when_intermediate_history_write_fails(self) -> None:
        import signal
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeProcess:
            returncode = None

            def poll(self):
                return None

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

        record = SimpleNamespace(
            process_id="process_1234567890",
            identity=identity(),
            script="test",
            package_manager="npm",
            pid=12345,
            started_at_utc="2026-12-22T00:00:00+00:00",
            process=FakeProcess(),
            status="running",
            stop_requested=False,
            exit_code=None,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()

        def persist_with_intermediate_failure(_record):
            if persist.call_count == 1:
                raise RuntimeError("simulated intermediate history failure")

        with patch.object(table, "_get", return_value=record), \
             patch.object(table, "_persist_record", autospec=True) as persist, \
             patch.object(table, "_signal_group") as signal_group:
            persist.side_effect = persist_with_intermediate_failure
            result = table.stop(
                process_id=record.process_id,
                identity=identity(),
                grace_seconds=0,
            )

        signal_group.assert_called_once_with(record, signal.SIGTERM)
        self.assertEqual(persist.call_count, 2)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["exit_code"], 0)

    def test_stop_preserves_failed_status_after_watcher_race(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeProcess:
            returncode = None

            def poll(self):
                return None

            def wait(self, timeout=None):
                # Simulate the watcher publishing failure during stop().
                record.status = "failed"
                self.returncode = 17
                return self.returncode

        record = SimpleNamespace(
            process_id="process_1234567890",
            identity=identity(),
            script="test",
            package_manager="npm",
            pid=12345,
            started_at_utc="2026-12-22T00:00:00+00:00",
            process=FakeProcess(),
            status="running",
            stop_requested=False,
            exit_code=None,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()

        with patch.object(table, "_get", return_value=record), \
             patch.object(table, "_persist_record"), \
             patch.object(table, "_signal_group"):
            result = table.stop(process_id="process_1234567890", identity=identity())

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit_code"], 17)

    def test_stop_attempts_termination_when_failed_process_is_still_alive(self) -> None:
        import signal
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeProcess:
            returncode = None

            def poll(self):
                return None

            def wait(self, timeout=None):
                self.returncode = 17
                return self.returncode

        record = SimpleNamespace(
            process_id="process_1234567890",
            identity=identity(),
            script="test",
            package_manager="npm",
            pid=12345,
            started_at_utc="2026-12-22T00:00:00+00:00",
            process=FakeProcess(),
            status="failed",
            stop_requested=False,
            exit_code=None,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()

        with patch.object(table, "_get", return_value=record), \
             patch.object(table, "_persist_record"), \
             patch.object(table, "_signal_group") as signal_group:
            result = table.stop(
                process_id=record.process_id,
                identity=identity(),
                grace_seconds=0,
            )

        signal_group.assert_called_once_with(record, signal.SIGTERM)
        self.assertTrue(record.stop_requested)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit_code"], 17)

    def test_stop_rejects_worker_that_does_not_exit(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeProcess:
            returncode = None

            def poll(self):
                return None

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

        class StuckWorker:
            def join(self, timeout=None):
                pass

            def is_alive(self):
                return True

        record = SimpleNamespace(
            process=FakeProcess(),
            status="running",
            stop_requested=False,
            exit_code=None,
            lock=threading.Lock(),
            reader=StuckWorker(),
            watcher=None,
        )
        table = WorkspaceProcessTable()

        with patch.object(table, "_get", return_value=record), \
             patch.object(table, "_persist_record"), \
             patch.object(table, "_signal_group"):
            with self.assertRaisesRegex(RuntimeError, "worker did not stop"):
                table.stop(process_id="process_1234567890", identity=identity())

    def test_stop_bounds_wait_after_sigkill(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        class StuckProcess:
            returncode = None

            def poll(self):
                return None

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired("test-process", timeout)

        record = SimpleNamespace(
            process_id="process_1234567890",
            identity=identity(),
            script="test",
            package_manager="npm",
            pid=12345,
            started_at_utc="2026-12-22T00:00:00+00:00",
            process=StuckProcess(),
            status="running",
            stop_requested=False,
            exit_code=None,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()

        with patch.object(table, "_get", return_value=record), \
             patch.object(table, "_persist_record"), \
             patch.object(table, "_signal_group") as signal_group:
            with self.assertRaisesRegex(RuntimeError, "did not exit"):
                table.stop(
                    process_id="process_1234567890",
                    identity=identity(),
                    grace_seconds=0,
                )

        self.assertEqual(signal_group.call_count, 2)
        self.assertEqual(record.status, "stopping")

    def test_shutdown_continues_cleanup_when_sigterm_fails(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeProcess:
            returncode = None

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

        process = FakeProcess()
        record = SimpleNamespace(
            process_id="process_shutdown_sigterm",
            process=process,
            status="running",
            stop_requested=False,
            exit_code=None,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()
        table._records[record.process_id] = record

        with patch.object(
            table,
            "_signal_group",
            side_effect=PermissionError("injected SIGTERM failure"),
        ), patch.object(table, "_persist_record") as persist:
            with self.assertRaisesRegex(RuntimeError, "SIGTERM"):
                table.shutdown()

        self.assertEqual(process.returncode, 0)
        self.assertEqual(record.status, "interrupted")
        self.assertEqual(record.exit_code, 0)
        self.assertEqual(persist.call_count, 2)

    def test_shutdown_reports_sigkill_failure_and_stuck_process(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        class StuckProcess:
            returncode = None

            def poll(self):
                return None

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired("stuck-process", timeout)

        process = StuckProcess()
        record = SimpleNamespace(
            process_id="process_shutdown_sigkill",
            process=process,
            status="running",
            stop_requested=False,
            exit_code=None,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()
        table._records[record.process_id] = record

        with patch.object(
            table,
            "_signal_group",
            side_effect=PermissionError("injected signal failure"),
        ) as signal_group, patch.object(table, "_persist_record"):
            with self.assertRaisesRegex(
                RuntimeError,
                "SIGTERM.*SIGKILL.*remained alive",
            ):
                table.shutdown()

        self.assertEqual(signal_group.call_count, 2)
        self.assertEqual(record.status, "stopping")
        self.assertIsNone(record.exit_code)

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


    def test_stop_signals_scope_even_when_launcher_process_already_exited(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        import signal

        class ExitedProcess:
            returncode = 0

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        record = SimpleNamespace(
            process_id="process_1234567890",
            identity=identity(),
            script="test",
            package_manager="npm",
            pid=12345,
            started_at_utc="2026-12-22T00:00:00+00:00",
            process=ExitedProcess(),
            scope_managed=True,
            status="completed",
            stop_requested=False,
            exit_code=0,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()
        with patch.object(table, "_get", return_value=record), \
             patch.object(table, "_persist_record"), \
             patch("nexbridge_agent.workspace_process_table.signal_workspace_process") as signal_scope:
            result = table.stop(
                process_id=record.process_id,
                identity=identity(),
                grace_seconds=0,
            )

        self.assertEqual(
            [call.args[1] for call in signal_scope.call_args_list],
            [signal.SIGTERM, signal.SIGKILL],
        )
        self.assertEqual(result["status"], "stopped")

    def test_watcher_kills_remaining_scope_after_leader_exits(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        import signal

        class ExitedProcess:
            returncode = 0

            def wait(self, timeout=None):
                return 0

            def poll(self):
                return 0

        record = SimpleNamespace(
            process_id="process_1234567890",
            process=ExitedProcess(),
            scope_managed=True,
            deadline=time.monotonic() + 5,
            reader=None,
            lock=threading.Lock(),
            status="running",
            stop_requested=False,
            exit_code=None,
        )
        table = WorkspaceProcessTable()
        with patch.object(table, "_persist_record"), \
             patch("nexbridge_agent.workspace_process_table.signal_workspace_process") as signal_scope:
            table._watch(record)

        signal_scope.assert_called_once_with(record.process_id, signal.SIGKILL)
        self.assertEqual(record.status, "completed")
        self.assertEqual(record.exit_code, 0)


    def test_shutdown_retries_cleanup_for_failed_scope_after_leader_exit(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        import signal

        class ExitedProcess:
            returncode = 1

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                return self.returncode

        record = SimpleNamespace(
            process_id="process_1234567890",
            process=ExitedProcess(),
            scope_managed=True,
            status="failed",
            stop_requested=False,
            exit_code=1,
            lock=threading.Lock(),
            reader=None,
            watcher=None,
        )
        table = WorkspaceProcessTable()
        table._records[record.process_id] = record

        with patch.object(table, "_persist_record"), patch(
            "nexbridge_agent.workspace_process_table.signal_workspace_process"
        ) as signal_scope:
            table.shutdown()

        self.assertEqual(
            [call.args[1] for call in signal_scope.call_args_list],
            [signal.SIGTERM, signal.SIGKILL],
        )
        self.assertEqual(record.status, "failed")



    def test_start_persists_recovery_reservation_before_launcher_invocation(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as root:
            history_path = Path(root) / "workspace-processes.sqlite3"
            table = WorkspaceProcessTable(history_path=history_path)
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)

            def starter(*, workspace_fd, argv, environment, process_id):
                import sqlite3
                with sqlite3.connect(history_path) as database:
                    row = database.execute(
                        "SELECT status, pid, scope_managed FROM workspace_processes WHERE process_id = ?",
                        (process_id,),
                    ).fetchone()
                self.assertEqual(row, ("starting", 0, 1))
                return _test_workspace_process_starter(
                    workspace_fd=workspace_fd,
                    argv=argv,
                    environment=environment,
                    process_id=process_id,
                )

            try:
                with patch(
                    "nexbridge_agent.workspace_process_table.start_workspace_process",
                    side_effect=starter,
                ):
                    started = table.start(
                        identity=identity(),
                        workspace_fd=fd,
                        argv=["/usr/bin/python3", "-c", "print('reservation-ok')"],
                        environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1"},
                    )
            finally:
                os.close(fd)

            deadline = time.monotonic() + 3
            result = table.read(process_id=str(started["process_id"]), identity=identity())
            while result["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
                result = table.read(process_id=str(started["process_id"]), identity=identity())
            self.assertEqual(result["status"], "completed")
            table.shutdown()

    def test_starting_history_is_cleaned_and_remains_recoverable(self) -> None:
        from unittest.mock import patch
        import signal

        with tempfile.TemporaryDirectory() as root:
            history_path = Path(root) / "workspace-processes.sqlite3"
            WorkspaceProcessTable(history_path=history_path)
            process_id = "process_1234567890"
            import sqlite3
            with sqlite3.connect(history_path) as database:
                database.execute(
                    """
                    INSERT INTO workspace_processes (
                        process_id, workspace_id, project_id, snapshot_id,
                        snapshot_digest, source_generation, script, package_manager,
                        pid, scope_managed, started_at_utc, status, exit_code,
                        output_json, next_sequence
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        process_id, identity().workspace_id, identity().project_id,
                        identity().snapshot_id, identity().snapshot_digest,
                        identity().source_generation, "dev", "npm", 0, 1,
                        "2026-12-23T00:00:00+00:00", "starting", None, "[]", 1,
                    ),
                )

            with patch(
                "nexbridge_agent.workspace_process_table.signal_workspace_process"
            ) as cleanup:
                recovered = WorkspaceProcessTable(history_path=history_path)
            cleanup.assert_called_once_with(process_id, signal.SIGKILL)
            self.assertEqual(
                recovered.read(process_id=process_id, identity=identity())["status"],
                "interrupted",
            )

            with patch(
                "nexbridge_agent.workspace_process_table.signal_workspace_process"
            ) as retry_cleanup:
                recovered_again = WorkspaceProcessTable(history_path=history_path)
            retry_cleanup.assert_called_once_with(process_id, signal.SIGKILL)
            self.assertEqual(
                recovered_again.read(process_id=process_id, identity=identity())["status"],
                "interrupted",
            )



if __name__ == "__main__":
    unittest.main()
