import importlib.util
import os
import types
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from nexbridge_agent.service import _prepare_executor_socket_parent
from nexbridge_agent import workspace_exec as WORKSPACE_EXEC


ROOT = Path(__file__).resolve().parents[2]
EXECUTOR_UNIT = ROOT / "deploy" / "systemd" / "nexbridge-executor.service"
EXECUTOR_ENV = ROOT / "deploy" / "systemd" / "executor.env.example"
EXECUTOR_SERVICE = ROOT / "deploy" / "systemd" / "nexbridge-executor.service"
AGENT_SERVICE = ROOT / "deploy" / "systemd" / "nexbridge-agent.service"
SERVICE_SOURCE = ROOT / "agent" / "nexbridge_agent" / "service.py"
BROKER_ENV = ROOT / "deploy" / "systemd" / "broker.env.example"
RUNBOOK = ROOT / "docs" / "PRODUCTION-INSTALLATION-RUNBOOK.md"
ROOT_CONTROLLER_PATH = ROOT / "scripts" / "nexbridge-host-acceptance-root.py"
ROOT_CONTROLLER_SPEC = importlib.util.spec_from_file_location("nexbridge_host_acceptance_root", ROOT_CONTROLLER_PATH)
ROOT_CONTROLLER = importlib.util.module_from_spec(ROOT_CONTROLLER_SPEC)
ROOT_CONTROLLER_SPEC.loader.exec_module(ROOT_CONTROLLER)

SANDBOX_HELPER_PATH = ROOT / "agent" / "packaging" / "nexbridge-executor-sandbox"
# The installed helper intentionally has no .py suffix, so load its source
# explicitly instead of relying on importlib's extension-based loader lookup.
SANDBOX_HELPER = types.ModuleType("nexbridge_executor_sandbox_helper")
exec(compile(SANDBOX_HELPER_PATH.read_text(encoding="utf-8"), str(SANDBOX_HELPER_PATH), "exec"), SANDBOX_HELPER.__dict__)


class ExecutorUnitSafetyGuardTest(unittest.TestCase):
    """Prevent the retired Executor unit from regaining direct source access."""

    def test_collected_scope_disappearance_is_not_misreported_as_system_manager_failure(self):
        unit = "nexbridge-workspace-" + "a" * 24 + ".service"
        with tempfile.TemporaryDirectory() as temp:
            SANDBOX_HELPER._CGROUP_ROOT = Path(temp)
            missing = mock.Mock(returncode=1, stdout=b"", stderr=f"Unit {unit} could not be found.\n".encode())
            with (
                mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
                mock.patch.object(SANDBOX_HELPER.subprocess, "run", return_value=missing),
            ):
                self.assertEqual(SANDBOX_HELPER._scope_properties(unit), ("not-found", "", "", "", "", "", ""))

    def test_prefixed_transient_unit_disappearance_is_accepted_only_without_cgroup(self):
        unit = "nexbridge-workspace-" + "c" * 24 + ".service"
        with tempfile.TemporaryDirectory() as temp:
            SANDBOX_HELPER._CGROUP_ROOT = Path(temp)
            missing = mock.Mock(
                returncode=1,
                stdout=b"",
                stderr=f"Failed to get properties: Unit {unit} not loaded.\n".encode(),
            )
            with (
                mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
                mock.patch.object(SANDBOX_HELPER.subprocess, "run", return_value=missing),
            ):
                self.assertEqual(
                    SANDBOX_HELPER._scope_properties(unit),
                    ("not-found", "", "", "", "", "", ""),
                )

    def test_missing_unit_message_is_not_accepted_while_its_cgroup_exists(self):
        unit = "nexbridge-workspace-" + "d" * 24 + ".service"
        with tempfile.TemporaryDirectory() as temp:
            SANDBOX_HELPER._CGROUP_ROOT = Path(temp)
            cgroup = Path(temp) / "system.slice" / unit
            cgroup.mkdir(parents=True)
            missing = mock.Mock(
                returncode=1,
                stdout=b"",
                stderr=f"Failed to get properties: Unit {unit} not loaded.\n".encode(),
            )
            with (
                mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
                mock.patch.object(SANDBOX_HELPER.subprocess, "run", return_value=missing),
                self.assertRaises(SystemExit),
            ):
                SANDBOX_HELPER._scope_properties(unit)

    def test_scope_query_uses_root_system_manager_transport_without_forcing_public_dbus(self):
        unit = "nexbridge-workspace-" + "e" * 24 + ".service"
        output = (
            "LoadState=loaded\n"
            "ControlGroup=/system.slice/" + unit + "\n"
            "User=993\nGroup=994\nKillMode=control-group\n"
            "ActiveState=active\nSubState=running\n"
        ).encode()
        completed = mock.Mock(returncode=0, stdout=output, stderr=b"")
        with (
            mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
            mock.patch.object(SANDBOX_HELPER.subprocess, "run", return_value=completed) as run,
        ):
            SANDBOX_HELPER._scope_properties(unit)
        self.assertEqual(
            run.call_args.kwargs["env"],
            {"PATH": "/usr/bin:/bin", "LANG": "C"},
        )

    def test_scope_stop_actions_use_root_system_manager_transport_without_forcing_public_dbus(self):
        unit = "nexbridge-workspace-" + "f" * 24 + ".service"
        completed = mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with (
            mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
            mock.patch.object(SANDBOX_HELPER.subprocess, "run", return_value=completed) as run,
        ):
            SANDBOX_HELPER._systemctl_action(["stop", unit], timeout=5, failure="stop failed")
        self.assertEqual(
            run.call_args.kwargs["env"],
            {"PATH": "/usr/bin:/bin", "LANG": "C"},
        )
        self.assertIn("DBUS_SYSTEM_BUS_ADDRESS", next(
            item for item in SANDBOX_HELPER._PROPERTIES if item.startswith("UnsetEnvironment=")
        ))

    def test_systemd_run_uses_clean_root_environment_without_public_dbus_override(self):
        command = ["/usr/bin/systemd-run", "--system", "--wait"]
        with mock.patch.object(SANDBOX_HELPER.os, "execve") as execve:
            SANDBOX_HELPER._exec_systemd_run(command)
        execve.assert_called_once_with(
            command[0], command, {"PATH": "/usr/bin:/bin", "LANG": "C"}
        )

    def test_scope_query_reports_systemctl_timeout_distinctly(self):
        unit = "nexbridge-workspace-" + "g" * 24 + ".service"
        timeout = SANDBOX_HELPER.subprocess.TimeoutExpired(cmd=["systemctl", "show"], timeout=5)
        with (
            mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
            mock.patch.object(SANDBOX_HELPER.subprocess, "run", side_effect=timeout),
            mock.patch.object(SANDBOX_HELPER, "fail", side_effect=RuntimeError) as fail,
            self.assertRaises(RuntimeError),
        ):
            SANDBOX_HELPER._scope_properties(unit)
        self.assertIn("timed out after 5 seconds", fail.call_args.args[0])

    def test_scope_query_reports_systemctl_os_error_distinctly(self):
        unit = "nexbridge-workspace-" + "h" * 24 + ".service"
        with (
            mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
            mock.patch.object(SANDBOX_HELPER.subprocess, "run", side_effect=PermissionError("Permission denied")),
            mock.patch.object(SANDBOX_HELPER, "fail", side_effect=RuntimeError) as fail,
            self.assertRaises(RuntimeError),
        ):
            SANDBOX_HELPER._scope_properties(unit)
        self.assertIn("PermissionError", fail.call_args.args[0])
        self.assertIn("Permission denied", fail.call_args.args[0])

    def test_scope_query_does_not_hide_a_real_system_manager_failure(self):
        unit = "nexbridge-workspace-" + "b" * 24 + ".service"
        with tempfile.TemporaryDirectory() as temp:
            SANDBOX_HELPER._CGROUP_ROOT = Path(temp)
            failed = mock.Mock(returncode=1, stdout=b"", stderr=b"Failed to connect to system bus.")
            with (
                mock.patch.object(SANDBOX_HELPER, "_trusted_executable", return_value=Path("/usr/bin/systemctl")),
                mock.patch.object(SANDBOX_HELPER.subprocess, "run", return_value=failed),
                self.assertRaises(SystemExit),
            ):
                SANDBOX_HELPER._scope_properties(unit)

    def test_host008_workspace_identity_uses_executor_identity_constraints(self):
        valid = {
            "workspace_id": "workspace_identifier_01",
            "project_id": "demo-app",
            "snapshot_id": "snapshot_identifier_01",
            "digest": "a" * 64,
            "source_generation": "b" * 64,
        }
        ROOT_CONTROLLER.validate_workspace_identity(valid)
        invalid = (
            {"workspace_id": "short"},
            {"snapshot_id": "not valid/id"},
            {"project_id": "../outside"},
            {"project_id": "x" * 65},
            {"digest": "A" * 64},
            {"source_generation": "f" * 63},
        )
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                ROOT_CONTROLLER.validate_workspace_identity({**valid, **change})

    def test_host008_policy_is_opened_without_following_symlinks_and_checked_on_same_fd(self):
        payload = b'{"projects":["demo-app"]}'
        directory_info = os.stat_result((stat.S_IFDIR | 0o755, 1, 1, 2, 0, 0, 0, 0, 0, 0))
        policy_info = os.stat_result((stat.S_IFREG | 0o600, 2, 1, 1, 0, 0, len(payload), 0, 0, 0))
        with (
            mock.patch.object(ROOT_CONTROLLER.os, "open", side_effect=[10, 11]) as open_file,
            mock.patch.object(ROOT_CONTROLLER.os, "fstat", side_effect=[directory_info, policy_info]) as fstat,
            mock.patch.object(ROOT_CONTROLLER.os, "read", side_effect=[payload, b""]),
            mock.patch.object(ROOT_CONTROLLER.os, "close") as close_file,
        ):
            policy = ROOT_CONTROLLER.read_executor_policy(Path("/etc/nexbridge/executor-sandbox.json"))
        self.assertEqual(policy, {"projects": ["demo-app"]})
        self.assertEqual([call.args[0] for call in fstat.call_args_list], [10, 11])
        self.assertTrue(open_file.call_args_list[1].args[1] & os.O_NOFOLLOW)
        self.assertEqual(open_file.call_args_list[1].kwargs["dir_fd"], 10)
        self.assertEqual(close_file.call_args_list[0].args, (11,))
        self.assertEqual(close_file.call_args_list[1].args, (10,))

    def test_host008_policy_rejects_symlink_owner_and_group_or_other_writable_file(self):
        directory_info = os.stat_result((stat.S_IFDIR | 0o755, 1, 1, 2, 0, 0, 0, 0, 0, 0))
        invalid_policy_infos = (
            os.stat_result((stat.S_IFREG | 0o600, 2, 1, 1, 1000, 0, 10, 0, 0, 0)),
            os.stat_result((stat.S_IFREG | 0o620, 2, 1, 1, 0, 0, 10, 0, 0, 0)),
            os.stat_result((stat.S_IFREG | 0o640, 2, 1, 1, 0, 0, 10, 0, 0, 0)),
            os.stat_result((stat.S_IFDIR | 0o700, 2, 1, 1, 0, 0, 10, 0, 0, 0)),
        )
        for invalid_info in invalid_policy_infos:
            with self.subTest(mode=oct(invalid_info.st_mode), uid=invalid_info.st_uid):
                with (
                    mock.patch.object(ROOT_CONTROLLER.os, "open", side_effect=[10, 11]),
                    mock.patch.object(ROOT_CONTROLLER.os, "fstat", side_effect=[directory_info, invalid_info]),
                    mock.patch.object(ROOT_CONTROLLER.os, "close"),
                    self.assertRaises(RuntimeError),
                ):
                    ROOT_CONTROLLER.read_executor_policy(Path("/etc/nexbridge/executor-sandbox.json"))
        with (
            mock.patch.object(ROOT_CONTROLLER.os, "open", side_effect=[10, OSError("symlink rejected")]) as open_file,
            mock.patch.object(ROOT_CONTROLLER.os, "fstat", return_value=directory_info),
            mock.patch.object(ROOT_CONTROLLER.os, "close"),
            self.assertRaises(RuntimeError),
        ):
            ROOT_CONTROLLER.read_executor_policy(Path("/etc/nexbridge/executor-sandbox.json"))
        self.assertTrue(open_file.call_args_list[1].args[1] & os.O_NOFOLLOW)

    def test_sandbox_helper_exception_is_limited_to_executor_process_tree(self):
        with (
            mock.patch.object(ROOT_CONTROLLER, "account", return_value=mock.sentinel.executor),
            mock.patch.object(ROOT_CONTROLLER, "base_environment", return_value={}),
            mock.patch.object(ROOT_CONTROLLER, "systemd_properties", return_value=[]),
            self.assertRaises(RuntimeError),
        ):
            ROOT_CONTROLLER.run_worker(
                Path("/tmp"), Path("/tmp/nexbridge-test"), {}, "nexbridge-executor",
                "not-process-tree", no_new_privileges=False, allow_sandbox_helper=True,
            )

    def test_host008_exposes_manager_transports_only_to_trusted_executor_worker(self):
        initial_properties = [
            "--property=InaccessiblePaths=-/run/user/1000 -/run/dbus/system_bus_socket -/run/systemd/private",
            "--property=RestrictSUIDSGID=yes",
            "--property=ReadWritePaths=/tmp/nexbridge-test",
        ]
        completed = mock.Mock(returncode=0, stdout="ok", stderr="")
        with (
            mock.patch.object(ROOT_CONTROLLER, "account", return_value=mock.sentinel.executor),
            mock.patch.object(ROOT_CONTROLLER, "base_environment", return_value={}),
            mock.patch.object(ROOT_CONTROLLER, "systemd_properties", return_value=initial_properties),
            mock.patch.object(ROOT_CONTROLLER.subprocess, "run", return_value=completed) as run,
        ):
            ROOT_CONTROLLER.run_worker(
                Path("/tmp"), Path("/tmp/nexbridge-test"), {}, "nexbridge-executor",
                "process-tree", no_new_privileges=False, allow_sandbox_helper=True,
            )
        command = run.call_args.args[0]
        self.assertIn("--property=InaccessiblePaths=-/run/user/1000", command)
        self.assertNotIn(
            "--property=InaccessiblePaths=-/run/user/1000 -/run/dbus/system_bus_socket -/run/systemd/private",
            command,
        )
        self.assertIn(
            "--property=ReadWritePaths=/tmp/nexbridge-test /var/lib/nexbridge/executor-sandbox-scopes",
            command,
        )
        self.assertNotIn("--property=RestrictSUIDSGID=yes", command)

    def test_workspace_scope_probe_rejects_visible_system_manager_sockets(self):
        masked_directory = types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o000)
        socket_info = types.SimpleNamespace(st_mode=stat.S_IFSOCK | 0o777)
        with mock.patch.object(
            WORKSPACE_EXEC.os, "stat", side_effect=[masked_directory, socket_info]
        ) as stat_call:
            with self.assertRaisesRegex(
                PermissionError, "protected manager socket: /run/systemd/private"
            ):
                WORKSPACE_EXEC._verify_system_manager_endpoints_hidden()
        self.assertEqual(
            [call.args[0] for call in stat_call.call_args_list],
            ["/run/dbus/system_bus_socket", "/run/systemd/private"],
        )

    def test_workspace_scope_probe_fails_closed_on_unexpected_stat_errors(self):
        with mock.patch.object(WORKSPACE_EXEC.os, "stat", side_effect=OSError(5, "I/O error")):
            with self.assertRaisesRegex(OSError, "I/O error"):
                WORKSPACE_EXEC._verify_system_manager_endpoints_hidden()

    def test_workspace_scope_probe_accepts_masked_manager_endpoints(self):
        masked_directory = types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o000)
        with mock.patch.object(WORKSPACE_EXEC.os, "stat", return_value=masked_directory):
            WORKSPACE_EXEC._verify_system_manager_endpoints_hidden()

    def test_workspace_process_scope_always_hides_both_system_manager_endpoints(self):
        self.assertEqual(
            SANDBOX_HELPER._workspace_inaccessible_paths(["/srv/nexbridge/projects"]),
            "InaccessiblePaths=/srv/nexbridge/projects /run/dbus/system_bus_socket /run/systemd/private",
        )
        self.assertEqual(
            SANDBOX_HELPER._workspace_inaccessible_paths([]),
            "InaccessiblePaths=/run/dbus/system_bus_socket /run/systemd/private",
        )


    def test_executor_unit_is_disabled_until_project_store_is_ready(self):
        unit = EXECUTOR_UNIT.read_text(encoding="utf-8")
        self.assertIn("ConditionPathExists=/run/nexbridge-project-store/project-store-ready", unit)
        self.assertIn("Requires=nexbridge-project-store.service", unit)
        self.assertIn("After=nexbridge-project-store.service", unit)

    def test_executor_unit_cannot_access_mutable_source_projects(self):
        unit = EXECUTOR_UNIT.read_text(encoding="utf-8")
        self.assertIn("InaccessiblePaths=/srv/nexbridge/projects", unit)
        self.assertNotIn("SupplementaryGroups=nexbridge-project-read", unit)
        self.assertNotIn("SupplementaryGroups=nexbridge-project-write", unit)
        writable = next(
            line for line in unit.splitlines()
            if line.startswith("ReadWritePaths=")
        )
        self.assertNotIn("/srv/nexbridge/projects", writable)

    def test_executor_socket_parent_is_group_traversable_and_mode_0750(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / "executor-runtime"
            parent.mkdir(mode=0o700)
            _prepare_executor_socket_parent(parent, expected_gid=os.getgid())
            info = parent.stat()
            self.assertEqual(info.st_uid, os.geteuid())
            self.assertEqual(info.st_gid, os.getgid())
            self.assertEqual(info.st_mode & 0o777, 0o750)

    def test_executor_runtime_directory_group_is_prepared_by_service_code(self):
        unit = EXECUTOR_SERVICE.read_text(encoding="utf-8")
        source = SERVICE_SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("RuntimeDirectoryGroup=", unit)
        self.assertIn("_prepare_executor_socket_parent(socket_path.parent, expected_gid=executor_rpc_gid)", source)
        self.assertIn("os.chmod(parent, 0o750, follow_symlinks=False)", source)
        self.assertIn('reject_extended_acl(parent, "Executor socket runtime directory")', source)

    def test_executor_has_only_the_minimum_sudo_and_proc_capabilities(self):
        unit = EXECUTOR_SERVICE.read_text(encoding="utf-8")
        self.assertIn(
            "CapabilityBoundingSet=CAP_SETUID CAP_SETGID CAP_SYS_PTRACE CAP_DAC_READ_SEARCH",
            unit,
        )
        self.assertIn("AmbientCapabilities=", unit)
        self.assertIn("/var/lib/nexbridge/executor-sandbox-scopes", unit)
        self.assertIn("ProtectProc=invisible", unit)
        self.assertIn("ProcSubset=pid", unit)
        self.assertIn("ProtectSystem=strict", unit)
        self.assertNotIn("CAP_DAC_OVERRIDE", unit)
        self.assertNotIn("CAP_SYS_ADMIN", unit)
        self.assertIn("broad process inspection", unit)
        self.assertIn("open_by_handle_at", RUNBOOK.read_text(encoding="utf-8"))
        self.assertNotIn("CapabilityBoundingSet=\n", unit)

    def test_runbook_audits_helper_path_access_and_dac_read_search_risk(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        helper = ROOT / "agent" / "packaging" / "nexbridge-executor-sandbox"
        helper_source = helper.read_text(encoding="utf-8")
        self.assertIn("CAP_DAC_READ_SEARCH", runbook)
        self.assertIn("workspace-records", runbook)
        self.assertIn("--workspace", runbook)
        self.assertIn("--stop", runbook)
        self.assertIn("--reconcile", runbook)
        self.assertIn("_read_workspace_record", helper_source)
        self.assertIn("_remove_scope_registration", helper_source)
        self.assertIn("_reconcile_scopes", helper_source)

    def test_agent_remains_unprivileged_without_sudo_helper_capabilities(self):
        unit = AGENT_SERVICE.read_text(encoding="utf-8")
        self.assertIn("NoNewPrivileges=yes", unit)
        self.assertIn("CapabilityBoundingSet=\n", unit)
        self.assertNotIn("sudo", unit.lower())
        self.assertNotIn("nexbridge-executor-sandbox", unit)

    def test_broker_env_uses_the_broker_project_store_socket(self):
        env = BROKER_ENV.read_text(encoding="utf-8")
        self.assertIn("NEXBRIDGE_PROJECT_STORE_SOCKET=/run/nexbridge-project-store/broker.sock", env)
        self.assertNotIn("project-store.sock", env)

    def test_runbook_is_anchored_to_requested_main_baseline(self):
        runbook = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("f00c37ba4dfe2c33d11809b3740bdd462b6dd8fd01ed9240e05a245baf514935", runbook)
        self.assertNotIn("27bd2422fea29981628876088cf8efbce1f908c44456e3d52db6a834a4327bf8", runbook)

    def test_executor_environment_is_snapshot_bound_and_path_free(self):
        env = EXECUTOR_ENV.read_text(encoding="utf-8")
        self.assertIn("NEXBRIDGE_PROJECT_STORE_UID=", env)
        self.assertIn("NEXBRIDGE_PROJECT_STORE_EXECUTOR_SOCKET=", env)
        self.assertIn("NEXBRIDGE_GRANT_PUBLIC_KEY_FILE=", env)
        self.assertNotIn("NEXBRIDGE_PROJECT_ROOT=", env)


if __name__ == "__main__":
    unittest.main()


def test_root_started_units_do_not_load_runner_controlled_libraries() -> None:
    source = ROOT_CONTROLLER_PATH.read_text(encoding="utf-8")
    assert 'f"--property=Environment=LD_LIBRARY_PATH=' not in source
    assert 'if key != "LD_LIBRARY_PATH"' in source
    assert source.count("/usr/bin/env LD_LIBRARY_PATH=") == 1
