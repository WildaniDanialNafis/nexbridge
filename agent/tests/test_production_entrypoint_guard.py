from pathlib import Path
import unittest


AGENT_SOURCE = (
    Path(__file__).resolve().parents[1]
    / "nexbridge_agent"
    / "agent.py"
).read_text(encoding="utf-8")


class ProductionEntryPointGuardTest(unittest.TestCase):
    """Regression tests for the production fail-closed startup invariant."""

    def test_production_is_the_default_execution_mode(self):
        self.assertIn(
            'os.environ.get("NEXBRIDGE_EXECUTION_MODE", "production")',
            AGENT_SOURCE,
        )

    def test_execution_guard_runs_after_complete_broker_validation_and_before_startup(self):
        guard_call = AGENT_SOURCE.index("validate_execution_target(")
        broker_allowlist = AGENT_SOURCE.index('parse_project_names(os.environ.get("NEXBRIDGE_BROKER_PROJECTS", ""))')
        metadata_mount = AGENT_SOURCE.index("validate_agent_metadata_mount(")
        manager_creation = AGENT_SOURCE.index("manager = ProcessManager(")
        relay_connect = AGENT_SOURCE.index("async with connect(")
        self.assertLess(broker_allowlist, guard_call)
        self.assertLess(metadata_mount, guard_call)
        self.assertLess(guard_call, manager_creation)
        self.assertLess(guard_call, relay_connect)

    def test_staging_entrypoint_uses_the_brokered_service_graph(self):
        self.assertIn('if execution_mode in {"production", "staging"}:', AGENT_SOURCE)
        self.assertIn('root = allowed_directory(execution_mode)', AGENT_SOURCE)
        self.assertIn('self.execution_mode in {"production", "staging"}', AGENT_SOURCE)

    def test_staging_systemd_unit_uses_the_shared_systemd_runtime(self):
        repository_root = Path(__file__).resolve().parents[2]
        unit = (repository_root / "deploy/systemd/nexbridge-agent-staging.service").read_text(encoding="utf-8")
        self.assertIn("WorkingDirectory=/opt/nexbridge/agent", unit)
        self.assertIn("EnvironmentFile=/etc/nexbridge/agent-staging.env", unit)
        self.assertIn("ExecStart=/opt/nexbridge/agent/.venv/bin/python -u -m nexbridge_agent.agent", unit)
        self.assertIn("Requires=nexbridge-executor.service", unit)
        self.assertIn("Conflicts=nexbridge-agent.service", unit)
        self.assertNotIn("run.sh", unit)
        self.assertNotIn("/opt/nexbridge-staging", unit)

    def test_staging_environment_template_requires_the_brokered_staging_contract(self):
        repository_root = Path(__file__).resolve().parents[2]
        environment = (repository_root / "deploy/systemd/agent-staging.env.example").read_text(encoding="utf-8")
        for required in (
            "NEXBRIDGE_EXECUTION_MODE=staging",
            "NEXBRIDGE_STAGING_RELAY_HOST=",
            "NEXBRIDGE_BROKER_SOCKET=",
            "NEXBRIDGE_BROKER_PROJECTS=",
            "NEXBRIDGE_PROJECT_ROOT=/srv/nexbridge/projects",
        ):
            self.assertIn(required, environment)

    def test_only_the_explicit_mode_variable_controls_execution_mode(self):
        self.assertEqual(
            AGENT_SOURCE.count("NEXBRIDGE_EXECUTION_MODE"),
            1,
            "Do not add undocumented production-mode bypass variables.",
        )


if __name__ == "__main__":
    unittest.main()
