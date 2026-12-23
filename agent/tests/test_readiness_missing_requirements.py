"""Focused Linux isolation regressions for previously uncovered readiness IDs."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.landlock import apply_workspace_landlock


class ExecutorIsolationReadinessTests(unittest.TestCase):
    def _run_confined(self, workspace: Path, operation) -> None:
        workspace_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
        pid = os.fork()
        if pid == 0:
            try:
                os.fchdir(workspace_fd)
                apply_workspace_landlock(workspace_fd)
                operation()
                os._exit(0)
            except BaseException:
                os._exit(91)
        os.close(workspace_fd)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)

    def test_iso_010_executor_cannot_read_or_write_source_project(self) -> None:
        """TEST-ID: ISO-010"""
        with tempfile.TemporaryDirectory(prefix="nexbridge-iso-source-") as root:
            base = Path(root)
            workspace, source = base / "workspace", base / "source"
            workspace.mkdir()
            source.mkdir()
            secret = source / "secret.txt"
            secret.write_text("owner-data", encoding="utf-8")

            def verify_denial() -> None:
                try:
                    secret.read_text(encoding="utf-8")
                except PermissionError:
                    pass
                else:
                    raise AssertionError("Executor read source project by path")
                try:
                    secret.write_text("tampered", encoding="utf-8")
                except PermissionError:
                    pass
                else:
                    raise AssertionError("Executor wrote source project by path")

            self._run_confined(workspace, verify_denial)
            self.assertEqual(secret.read_text(encoding="utf-8"), "owner-data")

    def test_iso_011_executor_cannot_access_another_workspace(self) -> None:
        """TEST-ID: ISO-011"""
        with tempfile.TemporaryDirectory(prefix="nexbridge-iso-sibling-") as root:
            base = Path(root)
            workspace, other = base / "workspace-a", base / "workspace-b"
            workspace.mkdir()
            other.mkdir()
            marker = other / "private.txt"
            marker.write_text("workspace-b", encoding="utf-8")

            def verify_denial() -> None:
                try:
                    marker.read_text(encoding="utf-8")
                except PermissionError:
                    return
                raise AssertionError("Executor accessed another workspace")

            self._run_confined(workspace, verify_denial)
            self.assertEqual(marker.read_text(encoding="utf-8"), "workspace-b")

    def test_iso_013_executor_launcher_inherits_only_workspace_descriptor(self) -> None:
        """TEST-ID: ISO-013"""
        from unittest.mock import patch
        from nexbridge_agent import workspace_process_launcher

        with tempfile.TemporaryDirectory(prefix="nexbridge-iso-fd-") as root:
            workspace_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with (
                    patch.object(workspace_process_launcher.subprocess, "Popen") as popen,
                    patch.object(
                        workspace_process_launcher,
                        "_read_startup_acknowledgement",
                        return_value=workspace_process_launcher._READY,
                    ) as read_ack,
                ):
                    workspace_process_launcher.start_workspace_process(
                        workspace_fd=workspace_fd,
                        argv=["/usr/bin/true"],
                        environment={"PATH": "/usr/bin"},
                    )
                command = popen.call_args.args[0]
                _, kwargs = popen.call_args
                self.assertIn("/usr/local/libexec/nexbridge-executor-sandbox", command)
                self.assertIn("--workspace-fd", command)
                self.assertNotIn("pass_fds", kwargs)
                self.assertTrue(kwargs["close_fds"])
                read_ack.assert_called_once_with(
                    popen.return_value.stdout,
                    timeout_seconds=workspace_process_launcher._STARTUP_ACK_TIMEOUT_SECONDS,
                )
            finally:
                os.close(workspace_fd)


    def test_os_004_untrusted_child_runs_without_root_privileges(self) -> None:
        """TEST-ID: OS-004"""
        import subprocess
        import sys

        with tempfile.TemporaryDirectory(prefix="nexbridge-os-privilege-") as root:
            workspace = Path(root) / "workspace"
            workspace.mkdir()
            workspace_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            repository_root = Path(__file__).resolve().parents[2]
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(repository_root / "agent")
            environment["PYTHONNOUSERSITE"] = "1"
            base_python = getattr(sys, "_base_executable", sys.executable)
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "nexbridge_agent.workspace_exec",
                        str(workspace_fd),
                        "--",
                        base_python,
                        "-c",
                        "import os; print(os.geteuid())",
                    ],
                    cwd=repository_root,
                    env=environment,
                    pass_fds=(workspace_fd,),
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            finally:
                os.close(workspace_fd)

        self.assertEqual(result.returncode, 0, result.stderr)
        child_euid = int(result.stdout.strip())
        self.assertNotEqual(child_euid, 0, "Untrusted child executed with root privileges")
        self.assertEqual(
            child_euid,
            os.geteuid(),
            "Untrusted child identity differs from the dedicated Executor service identity",
        )


if __name__ == "__main__":
    unittest.main()
