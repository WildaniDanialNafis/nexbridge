from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from nexbridge_agent import workspace_process_launcher


class WorkspaceLauncherCommandTests(unittest.TestCase):
    def test_command_uses_root_helper_and_only_workspace_fd_identity(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                command = workspace_process_launcher.workspace_launcher_argv(
                    descriptor, ["/usr/bin/env", "FOO=bar"]
                )
            finally:
                os.close(descriptor)
        self.assertEqual(command[:3], [
            "/usr/bin/sudo", "-n", "/usr/local/libexec/nexbridge-executor-sandbox"
        ])
        self.assertEqual(command[3], "--workspace")
        self.assertEqual(command[4], "--workspace-pid")
        self.assertTrue(command[5].isdigit())
        self.assertEqual(command[6:8], ["--workspace-fd", str(descriptor)])
        self.assertEqual(command[8], "--python")
        self.assertEqual(command[10], "--pythonpath")
        self.assertEqual(command[12], "--")
        self.assertEqual(command[13:], ["/usr/bin/env", "FOO=bar"])
        self.assertNotIn("--user", command)

    def test_rejects_closed_or_non_directory_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            file_path = Path(root) / "file"
            file_path.write_text("data", encoding="utf-8")
            file_fd = os.open(file_path, os.O_RDONLY)
            try:
                with self.assertRaises(ValueError):
                    workspace_process_launcher.workspace_launcher_argv(
                        file_fd, ["/usr/bin/true"]
                    )
            finally:
                os.close(file_fd)
            with self.assertRaises(ValueError):
                workspace_process_launcher.workspace_launcher_argv(
                    file_fd, ["/usr/bin/true"]
                )

    def test_rejects_invalid_commands(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                for argv in ([], ["x\x00y"], [""], ["ok", 1]):
                    with self.subTest(argv=argv), self.assertRaises(ValueError):
                        workspace_process_launcher.workspace_launcher_argv(
                            descriptor, argv
                        )
            finally:
                os.close(descriptor)

    def test_fixed_preflight_uses_authenticated_workspace_fd_and_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch(
                    "nexbridge_agent.workspace_process_launcher.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, b"", b""),
                ) as run:
                    workspace_process_launcher.verify_workspace_sandbox(descriptor)
                command = run.call_args.args[0]
                self.assertEqual(command[0:4], [
                    "/usr/bin/sudo", "-n", "/usr/local/libexec/nexbridge-executor-sandbox", "--verify"
                ])
                self.assertEqual(command[4:6], ["--workspace-pid", str(os.getpid())])
                self.assertEqual(command[6:8], ["--workspace-fd", str(descriptor)])
                self.assertNotIn("--", command)
                with patch(
                    "nexbridge_agent.workspace_process_launcher.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 126, b"", b"property rejected"),
                ):
                    with self.assertRaisesRegex(RuntimeError, "property rejected"):
                        workspace_process_launcher.verify_workspace_sandbox(descriptor)
            finally:
                os.close(descriptor)

    def test_spawn_waits_until_root_helper_pins_workspace_fd(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                process = MagicMock()
                process.stdout.readline.return_value = b"NEXBRIDGE_WORKSPACE_FD_PINNED\n"
                with patch.object(
                    workspace_process_launcher.subprocess, "Popen", return_value=process
                ) as popen:
                    result = workspace_process_launcher.start_workspace_process(
                        workspace_fd=descriptor,
                        argv=["/usr/bin/true"],
                        environment={"PATH": "/usr/bin"},
                    )
                self.assertIs(result, process)
                args, kwargs = popen.call_args
                self.assertEqual(args[0][0:3], [
                    "/usr/bin/sudo", "-n", "/usr/local/libexec/nexbridge-executor-sandbox"
                ])
                self.assertTrue(kwargs["close_fds"])
                self.assertNotIn("cwd", kwargs)
                self.assertNotIn("pass_fds", kwargs)
                self.assertEqual(kwargs["stdin"], workspace_process_launcher.subprocess.DEVNULL)
                process.stdout.readline.assert_called_once()
            finally:
                os.close(descriptor)

    def test_spawn_fails_closed_without_fd_pinning_acknowledgement(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                process = MagicMock()
                process.stdout.readline.return_value = b"policy rejected\n"
                process.wait.return_value = 126
                with patch.object(
                    workspace_process_launcher.subprocess, "Popen", return_value=process
                ):
                    with self.assertRaisesRegex(RuntimeError, "before pinning"):
                        workspace_process_launcher.start_workspace_process(
                            workspace_fd=descriptor,
                            argv=["/usr/bin/true"],
                            environment={"PATH": "/usr/bin"},
                        )
                process.wait.assert_called_once()
            finally:
                os.close(descriptor)

    def test_rejects_invalid_environment(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(ValueError):
                    workspace_process_launcher.start_workspace_process(
                        workspace_fd=descriptor,
                        argv=["/usr/bin/true"],
                        environment={"PATH": "bad\x00path"},
                    )
            finally:
                os.close(descriptor)

    def test_privileged_helper_compiles_and_uses_system_manager_policy(self) -> None:
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        source = helper.read_text(encoding="utf-8")
        compile(source, str(helper), "exec")
        for required in (
            '"--system"',
            '"NoNewPrivileges=yes"',
            '"PrivateUsers=yes"',
            '"ProtectSystem=strict"',
            '"PrivateTmp=yes"',
            '"BindPaths="',
            '"ReadWritePaths=/workspace"',
            '"InaccessiblePaths="',
            '"KillMode=control-group"',
            '"--verify-scope"',
            'record["state"] != "opened"',
            'os.environ.get("SUDO_UID"',
        ):
            self.assertIn(required, source)
        self.assertNotIn('"--user"', source)


if __name__ == "__main__":
    unittest.main()
