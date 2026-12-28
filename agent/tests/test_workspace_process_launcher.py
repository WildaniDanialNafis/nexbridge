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
        self.assertEqual(command[12], "--process-id")
        self.assertRegex(command[13], r"^[A-Za-z0-9_-]{16,64}$")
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

    def test_workspace_unit_name_matches_systemd_scope_suffix(self) -> None:
        self.assertEqual(
            workspace_process_launcher.workspace_unit_name("workspace_process_123456"),
            "nexbridge-workspace-workspace_process_123456.service",
        )
    def test_startup_reconciliation_uses_only_the_fixed_root_helper(self) -> None:
        with patch(
            "nexbridge_agent.workspace_process_launcher.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ) as run:
            workspace_process_launcher.reconcile_workspace_scopes()
        self.assertEqual(run.call_args.args[0], [
            "/usr/bin/sudo", "-n",
            "/usr/local/libexec/nexbridge-executor-sandbox", "--reconcile",
        ])
        self.assertEqual(run.call_args.kwargs["timeout"], 420.0)
    def test_stop_uses_the_same_authenticated_workspace_fd_and_process_id(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            process_id = "workspace_process_123456"
            try:
                with patch(
                    "nexbridge_agent.workspace_process_launcher.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, b"", b""),
                ) as run:
                    workspace_process_launcher.stop_workspace_scope(
                        descriptor, process_id=process_id
                    )
                command = run.call_args.args[0]
                self.assertEqual(command[:4], [
                    "/usr/bin/sudo", "-n",
                    "/usr/local/libexec/nexbridge-executor-sandbox", "--stop",
                ])
                self.assertEqual(command[4:8], [
                    "--workspace-pid", str(os.getpid()),
                    "--workspace-fd", str(descriptor),
                ])
                self.assertEqual(command[12:], ["--process-id", process_id, "--grace-ms", "3000"])
                self.assertEqual(run.call_args.kwargs["timeout"], 45.0)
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
                self.assertEqual(command[12], "--process-id")
                self.assertRegex(command[13], r"^[A-Za-z0-9_-]{16,64}$")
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
                    patch.object(workspace_process_launcher, "stop_workspace_scope"),
                ):
                    with self.assertRaisesRegex(
                        RuntimeError, "acknowledgement timed out"
                    ):
                        workspace_process_launcher.start_workspace_process(
                            workspace_fd=descriptor,
                            argv=["/usr/bin/true"],
                            environment={"PATH": "/usr/bin"},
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
                    patch.object(workspace_process_launcher, "stop_workspace_scope"),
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

    def test_scope_stop_waits_for_registered_launcher_before_removing_missing_unit(self) -> None:
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        namespace = {"__name__": "nexbridge_executor_sandbox_test"}
        exec(compile(helper.read_text(encoding="utf-8"), str(helper), "exec"), namespace)
        process_id = "workspace_process_123456"
        registration = {
            "version": 1,
            "process_id": process_id,
            "workspace_id": "workspace_123456789",
            "executor_uid": 993,
            "workspace_dev": 1,
            "workspace_ino": 2,
            "unit_name": f"nexbridge-workspace-{process_id}.service",
            "launcher_pid": 1234,
            "launcher_start_time": 9876,
        }
        missing = ("not-found", "", "", "", "", "", "")
        pending = MagicMock(side_effect=[True, False])
        remove = MagicMock()
        with (
            patch.dict(namespace, {"_scope_properties": lambda _unit: missing}),
            patch.dict(namespace, {"_launcher_is_pending": pending}),
            patch.dict(namespace, {"_remove_scope_registration": remove}),
            patch.object(Path, "exists", return_value=False),
        ):
            namespace["_stop_registered_scope"](registration, {})
        self.assertEqual(pending.call_count, 2)
        remove.assert_called_once_with(process_id)

    def test_scope_stop_fails_closed_if_launcher_never_finishes_registering_unit(self) -> None:
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        namespace = {"__name__": "nexbridge_executor_sandbox_test"}
        exec(compile(helper.read_text(encoding="utf-8"), str(helper), "exec"), namespace)
        process_id = "workspace_process_123456"
        registration = {
            "version": 1,
            "process_id": process_id,
            "workspace_id": "workspace_123456789",
            "executor_uid": 993,
            "workspace_dev": 1,
            "workspace_ino": 2,
            "unit_name": f"nexbridge-workspace-{process_id}.service",
            "launcher_pid": 1234,
            "launcher_start_time": 9876,
        }
        missing = ("not-found", "", "", "", "", "", "")
        remove = MagicMock()
        with (
            patch.dict(namespace, {"_scope_properties": lambda _unit: missing}),
            patch.dict(namespace, {"_launcher_is_pending": lambda _registration: True}),
            patch.dict(namespace, {"_remove_scope_registration": remove}),
            patch.dict(namespace, {"_SCOPE_STARTUP_TIMEOUT": 0.01}),
            patch.object(Path, "exists", return_value=False),
        ):
            with self.assertRaises(SystemExit) as raised:
                namespace["_stop_registered_scope"](registration, {})
        self.assertEqual(raised.exception.code, 126)
        remove.assert_not_called()

    def test_scope_stop_fails_closed_for_legacy_registration_without_launcher_identity(self) -> None:
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        namespace = {"__name__": "nexbridge_executor_sandbox_test"}
        exec(compile(helper.read_text(encoding="utf-8"), str(helper), "exec"), namespace)
        process_id = "workspace_process_123456"
        registration = {
            "version": 1,
            "process_id": process_id,
            "workspace_id": "workspace_123456789",
            "executor_uid": 993,
            "workspace_dev": 1,
            "workspace_ino": 2,
            "unit_name": f"nexbridge-workspace-{process_id}.service",
        }
        missing = ("not-found", "", "", "", "", "", "")
        remove = MagicMock()
        with (
            patch.dict(namespace, {"_scope_properties": lambda _unit: missing}),
            patch.dict(namespace, {"_remove_scope_registration": remove}),
            patch.object(Path, "exists", return_value=False),
        ):
            with self.assertRaises(SystemExit) as raised:
                namespace["_stop_registered_scope"](registration, {})
        self.assertEqual(raised.exception.code, 126)
        remove.assert_not_called()

    def test_registered_launcher_start_time_uses_linux_proc_stat(self) -> None:
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        namespace = {"__name__": "nexbridge_executor_sandbox_test"}
        exec(compile(helper.read_text(encoding="utf-8"), str(helper), "exec"), namespace)
        start_time = namespace["_process_start_time"](os.getpid())
        self.assertIs(type(start_time), int)
        self.assertGreaterEqual(start_time, 0)

    def _load_helper(self):
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        namespace = {"__name__": "nexbridge_executor_sandbox_test"}
        exec(compile(helper.read_text(encoding="utf-8"), str(helper), "exec"), namespace)
        namespace["_trusted_executable"] = lambda raw, _label: Path(raw)
        return namespace

    def test_helper_launches_a_transient_service_not_a_scope(self) -> None:
        namespace = self._load_helper()
        package_root = MagicMock()
        package_root.is_absolute.return_value = True
        package_root.is_symlink.return_value = False
        package_root.resolve.return_value = package_root
        package_root.stat.return_value = MagicMock(st_mode=0o040755, st_uid=0)
        namespace["Path"] = lambda _raw: package_root
        command = namespace["_build_scope"](
            993, 2001, 9, "/usr/bin/python3", "/opt/x", [], ["/usr/bin/true"],
            process_id="workspace_process_123456",
        )
        self.assertNotIn("--scope", command)
        for required in ("--wait", "--pipe", "--property=Type=exec",
                         "--unit=nexbridge-workspace-workspace_process_123456.service"):
            self.assertIn(required, command)

    def test_helper_parses_unit_properties_by_name(self) -> None:
        namespace = self._load_helper()
        unit_name = "nexbridge-workspace-" + "a" * 24 + ".service"
        output = (b"KillMode=control-group\nUser=993\nGroup=2001\nLoadState=loaded\n"
                  b"ActiveState=active\nSubState=running\n"
                  + f"ControlGroup=/system.slice/{unit_name}\n".encode())
        with patch.object(namespace["subprocess"], "run",
                          return_value=MagicMock(returncode=0, stdout=output)):
            values = namespace["_scope_properties"](unit_name)
        self.assertEqual(values, ("loaded", f"/system.slice/{unit_name}", "993", "2001",
                                  "control-group", "active", "running"))

    def test_helper_stop_action_tolerates_only_an_already_collected_unit(self) -> None:
        namespace = self._load_helper()
        for load_state, should_fail in (("not-found", False), ("loaded", True)):
            namespace["_scope_properties"] = lambda _unit: (load_state,) + ("",) * 6
            with patch.object(namespace["subprocess"], "run", return_value=MagicMock(returncode=5)):
                call = lambda: namespace["_systemctl_action"](["stop", "a.service"], timeout=5, failure="x")
                if should_fail:
                    with self.assertRaises(SystemExit):
                        call()
                else:
                    call()

    def test_helper_always_hides_service_sockets_and_probes_by_opening(self) -> None:
        namespace = self._load_helper()
        for path in ("/run/nexbridge-executor", "/run/nexbridge-project-store",
                     "/run/nexbridge-project-store-executor"):
            self.assertIn(path, namespace["_ALWAYS_HIDDEN"])
        self.assertIn("os.open(name, os.O_RDONLY | os.O_DIRECTORY)", namespace["_PROBE"])
        self.assertNotIn("os.stat(name)", namespace["_PROBE"])

    def test_privileged_helper_compiles_and_uses_system_manager_policy(self) -> None:
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        source = helper.read_text(encoding="utf-8")
        compile(source, str(helper), "exec")
        workspace_exec = Path(__file__).parents[1] / "nexbridge_agent" / "workspace_exec.py"
        exec_source = workspace_exec.read_text(encoding="utf-8")
        self.assertIn('os.write(1, b"NEXBRIDGE_WORKSPACE_FD_PINNED\\n")', exec_source)
        self.assertNotIn('os.write(1, _READY)', source)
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
            '"--verify-scope"',
            'record["state"] != "opened"',
            'os.environ.get("SUDO_UID"',
            '_SCOPE_REGISTRY = Path("/var/lib/nexbridge/executor-sandbox-scopes")',
            'os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL',
            '"--stop"',
            '"cgroup.events"',
            'values["populated"] == "0"',
            '["stop", unit_name]',
            '["kill", "--signal=TERM", "--kill-whom=all", unit_name]',
            '["kill", "--signal=KILL", "--kill-whom=all", unit_name]',
            '"--grace-ms"',
            'def _reconcile_scopes(config: dict) -> None:',
            'if caller_uid != executor.pw_uid:',
            'require_open_record=(mode != "--stop")',
        ):
            self.assertIn(required, source)
        self.assertNotIn('"--user"', source)
        installer = (Path(__file__).parents[1] / "packaging" / "install-executor-sandbox.sh").read_text(encoding="utf-8")
        self.assertIn('install -d -o root -g root -m 0700 "$SCOPE_REGISTRY"', installer)




if __name__ == "__main__":
    unittest.main()
