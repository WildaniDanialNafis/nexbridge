from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent import workspace_process_launcher


class WorkspaceLauncherCommandTests(unittest.TestCase):
    def test_command_uses_fd_and_never_accepts_project_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                command = workspace_process_launcher.workspace_launcher_argv(
                    descriptor, ["/usr/bin/env", "FOO=bar"]
                )
            finally:
                os.close(descriptor)
        self.assertEqual(command[1], "-m")
        self.assertEqual(command[2], "nexbridge_agent.workspace_exec")
        self.assertTrue(command[3].isdigit())
        self.assertEqual(command[4], "--")
        self.assertEqual(command[5:], ["/usr/bin/env", "FOO=bar"])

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

    def test_spawn_passes_only_workspace_fd_and_no_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(
                    workspace_process_launcher.subprocess, "Popen"
                ) as popen:
                    workspace_process_launcher.start_workspace_process(
                        workspace_fd=descriptor,
                        argv=["/usr/bin/true"],
                        environment={"PATH": "/usr/bin"},
                    )
                args, kwargs = popen.call_args
                self.assertEqual(kwargs["pass_fds"], (descriptor,))
                self.assertTrue(kwargs["close_fds"])
                self.assertNotIn("cwd", kwargs)
                self.assertEqual(kwargs["stdin"], workspace_process_launcher.subprocess.DEVNULL)
                self.assertEqual(args[0][3], str(descriptor))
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


if __name__ == "__main__":
    unittest.main()
