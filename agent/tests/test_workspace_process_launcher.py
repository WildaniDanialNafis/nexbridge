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
                    descriptor, ["/usr/bin/env", "FOO=bar"], process_id="process_1234567890"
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
        self.assertEqual(command[12:14], ["--process-id", "process_1234567890"])
        self.assertEqual(command[14], "--")
        self.assertEqual(command[15:], ["/usr/bin/env", "FOO=bar"])
        self.assertNotIn("--user", command)

    def test_rejects_closed_or_non_directory_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            file_path = Path(root) / "file"
            file_path.write_text("data", encoding="utf-8")
            file_fd = os.open(file_path, os.O_RDONLY)
            try:
                with self.assertRaises(ValueError):
                    workspace_process_launcher.workspace_launcher_argv(
                        file_fd, ["/usr/bin/true"], process_id="process_1234567890"
                    )
            finally:
                os.close(file_fd)
            with self.assertRaises(ValueError):
                workspace_process_launcher.workspace_launcher_argv(
                    file_fd, ["/usr/bin/true"], process_id="process_1234567890"
                )

    def test_rejects_invalid_commands(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                for argv in ([], ["x\x00y"], [""], ["ok", 1]):
                    with self.subTest(argv=argv), self.assertRaises(ValueError):
                        workspace_process_launcher.workspace_launcher_argv(
                            descriptor, argv, process_id="process_1234567890"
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

    def test_acknowledgement_reader_reads_real_pipe(self) -> None:
        read_fd, write_fd = os.pipe()
        stream = os.fdopen(read_fd, "rb", buffering=0)
        try:
            os.write(write_fd, workspace_process_launcher._READY)
            result = workspace_process_launcher._read_startup_acknowledgement(
                stream, timeout_seconds=1.0
            )
            self.assertEqual(result, workspace_process_launcher._READY)
        finally:
            stream.close()
            os.close(write_fd)

    def test_acknowledgement_reader_times_out_when_pipe_stays_open(self) -> None:
        read_fd, write_fd = os.pipe()
        stream = os.fdopen(read_fd, "rb", buffering=0)
        try:
            with self.assertRaises(TimeoutError):
                workspace_process_launcher._read_startup_acknowledgement(
                    stream, timeout_seconds=0.02
                )
        finally:
            stream.close()
            os.close(write_fd)

    def test_startup_cleanup_escalates_to_kill_after_timeout(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        process.wait.side_effect = [
            subprocess.TimeoutExpired("helper", 3.0),
            0,
        ]

        workspace_process_launcher._terminate_startup_process(process)

        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)
        process.wait.assert_any_call(timeout=3.0)

    def test_spawn_cleans_up_when_acknowledgement_times_out(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                process = MagicMock()
                process.poll.return_value = None
                with (
                    patch.object(
                        workspace_process_launcher,
                        "_read_startup_acknowledgement",
                        side_effect=TimeoutError("simulated timeout"),
                    ),
                    patch.object(
                        workspace_process_launcher.subprocess,
                        "Popen",
                        return_value=process,
                    ),
                ):
                    with self.assertRaisesRegex(
                        RuntimeError, "acknowledgement timed out"
                    ):
                        workspace_process_launcher.start_workspace_process(
                            workspace_fd=descriptor,
                            argv=["/usr/bin/true"],
                            environment={"PATH": "/usr/bin"},
                            process_id="process_1234567890",
                        )

                process.terminate.assert_called_once()
                process.wait.assert_called_once_with(timeout=3.0)
                process.kill.assert_not_called()
            finally:
                os.close(descriptor)

    def test_spawn_waits_until_root_helper_pins_workspace_fd(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                process = MagicMock()
                with (
                    patch.object(
                        workspace_process_launcher,
                        "_read_startup_acknowledgement",
                        return_value=workspace_process_launcher._READY,
                    ) as read_ack,
                    patch.object(
                        workspace_process_launcher.subprocess, "Popen", return_value=process
                    ) as popen,
                ):
                    result = workspace_process_launcher.start_workspace_process(
                        workspace_fd=descriptor,
                        argv=["/usr/bin/true"],
                        environment={"PATH": "/usr/bin"},
                        process_id="process_1234567890",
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
                read_ack.assert_called_once_with(
                    process.stdout,
                    timeout_seconds=workspace_process_launcher._STARTUP_ACK_TIMEOUT_SECONDS,
                )
            finally:
                os.close(descriptor)

    def test_spawn_fails_closed_without_fd_pinning_acknowledgement(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                process = MagicMock()
                process.poll.return_value = None
                with (
                    patch.object(
                        workspace_process_launcher,
                        "_read_startup_acknowledgement",
                        return_value=b"policy rejected\n",
                    ),
                    patch.object(
                        workspace_process_launcher.subprocess, "Popen", return_value=process
                    ),
                ):
                    with self.assertRaisesRegex(RuntimeError, "before pinning"):
                        workspace_process_launcher.start_workspace_process(
                            workspace_fd=descriptor,
                            argv=["/usr/bin/true"],
                            environment={"PATH": "/usr/bin"},
                        )
                process.terminate.assert_called_once()
                process.wait.assert_called_once_with(timeout=3.0)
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
            'BindPaths=',
            '"ReadWritePaths=/workspace"',
            '"InaccessiblePaths="',
            '"KillMode=control-group"',
            '"--process-id"',
            '"--signal"',
            '"--kill-whom=all"',
            '--description=NexBridge workspace process ',
            '"--verify-scope"',
            'record["state"] != "opened"',
            'os.environ.get("SUDO_UID"',
        ):
            self.assertIn(required, source)
        self.assertNotIn('"--user"', source)


    def test_scope_signal_kills_all_control_group_members_and_confirms_inactive(self) -> None:
        from types import SimpleNamespace
        import signal

        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        namespace = {"__name__": "nexbridge_executor_sandbox_test"}
        exec(compile(helper.read_text(encoding="utf-8"), str(helper), "exec"), namespace)
        process_id = "process_1234567890"
        active_states = iter((b"active", b"inactive"))
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if command[1] == "show":
                prop = command[2].split("=", 1)[1]
                if prop == "LoadState":
                    return subprocess.CompletedProcess(command, 0, b"loaded", b"")
                if prop == "Description":
                    return subprocess.CompletedProcess(
                        command, 0, f"NexBridge workspace process {process_id}".encode(), b""
                    )
                if prop == "ActiveState":
                    return subprocess.CompletedProcess(command, 0, next(active_states), b"")
            if command[1] == "kill":
                return subprocess.CompletedProcess(command, 0, b"", b"")
            self.fail(f"Unexpected systemctl invocation: {command}")

        with (
            patch.dict(os.environ, {"SUDO_UID": "993"}),
            patch.object(namespace["pwd"], "getpwnam", return_value=SimpleNamespace(pw_uid=993, pw_gid=968)),
            patch.object(namespace["grp"], "getgrnam", return_value=SimpleNamespace(gr_gid=968)),
            patch.dict(namespace, {"_trusted_executable": lambda _path, _label: Path("/usr/bin/systemctl")}),
            patch.object(namespace["subprocess"], "run", side_effect=run),
        ):
            namespace["_signal_scope"](
                {"executor_user": "nexbridge-executor", "executor_group": "nexbridge-executor"},
                process_id,
                "KILL",
            )

        kill = next(command for command in calls if command[1] == "kill")
        self.assertEqual(
            kill,
            [
                "/usr/bin/systemctl", "kill", "--kill-whom=all",
                "--signal=SIGKILL", f"nexbridge-workspace-{process_id}.scope",
            ],
        )

    def test_scope_signal_refuses_a_unit_with_mismatched_description(self) -> None:
        from types import SimpleNamespace

        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        namespace = {"__name__": "nexbridge_executor_sandbox_test"}
        exec(compile(helper.read_text(encoding="utf-8"), str(helper), "exec"), namespace)

        def run(command, **kwargs):
            prop = command[2].split("=", 1)[1]
            value = b"loaded" if prop == "LoadState" else b"unrelated systemd unit"
            return subprocess.CompletedProcess(command, 0, value, b"")

        with (
            patch.dict(os.environ, {"SUDO_UID": "993"}),
            patch.object(namespace["pwd"], "getpwnam", return_value=SimpleNamespace(pw_uid=993, pw_gid=968)),
            patch.object(namespace["grp"], "getgrnam", return_value=SimpleNamespace(gr_gid=968)),
            patch.dict(namespace, {"_trusted_executable": lambda _path, _label: Path("/usr/bin/systemctl")}),
            patch.object(namespace["subprocess"], "run", side_effect=run) as run_systemctl,
        ):
            with self.assertRaises(SystemExit) as raised:
                namespace["_signal_scope"](
                    {"executor_user": "nexbridge-executor", "executor_group": "nexbridge-executor"},
                    "process_1234567890",
                    "KILL",
                )

        self.assertEqual(raised.exception.code, 126)
        self.assertEqual(run_systemctl.call_count, 2)



if __name__ == "__main__":
    unittest.main()
