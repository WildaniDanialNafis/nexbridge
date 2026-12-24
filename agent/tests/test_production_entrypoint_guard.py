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

    def test_execution_guard_runs_before_manager_or_relay_startup(self):
        guard_call = AGENT_SOURCE.index("validate_execution_target(")
        broker_configuration_validation = AGENT_SOURCE.index(
            "broker_projects=broker_projects", guard_call
        )
        manager_creation = AGENT_SOURCE.index("manager = ProcessManager(")
        relay_connect = AGENT_SOURCE.index("async with connect(")
        self.assertLess(guard_call, broker_configuration_validation)
        self.assertLess(broker_configuration_validation, manager_creation)
        self.assertLess(manager_creation, relay_connect)

    def test_only_the_explicit_mode_variable_controls_execution_mode(self):
        self.assertEqual(
            AGENT_SOURCE.count("NEXBRIDGE_EXECUTION_MODE"),
            1,
            "Do not add undocumented production-mode bypass variables.",
        )


if __name__ == "__main__":
    unittest.main()
