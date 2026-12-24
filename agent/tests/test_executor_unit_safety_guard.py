import os
from pathlib import Path
import tempfile
import unittest

from nexbridge_agent.service import _prepare_executor_socket_parent


ROOT = Path(__file__).resolve().parents[2]
EXECUTOR_UNIT = ROOT / "deploy" / "systemd" / "nexbridge-executor.service"
EXECUTOR_ENV = ROOT / "deploy" / "systemd" / "executor.env.example"
EXECUTOR_SERVICE = ROOT / "deploy" / "systemd" / "nexbridge-executor.service"
AGENT_SERVICE = ROOT / "deploy" / "systemd" / "nexbridge-agent.service"
SERVICE_SOURCE = ROOT / "agent" / "nexbridge_agent" / "service.py"
BROKER_ENV = ROOT / "deploy" / "systemd" / "broker.env.example"
RUNBOOK = ROOT / "docs" / "PRODUCTION-INSTALLATION-RUNBOOK.md"


class ExecutorUnitSafetyGuardTest(unittest.TestCase):
    """Prevent the retired Executor unit from regaining direct source access."""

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
