from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
EXECUTOR_UNIT = ROOT / "deploy" / "systemd" / "nexbridge-executor.service"
EXECUTOR_ENV = ROOT / "deploy" / "systemd" / "executor.env.example"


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

    def test_executor_environment_is_snapshot_bound_and_path_free(self):
        env = EXECUTOR_ENV.read_text(encoding="utf-8")
        self.assertIn("NEXBRIDGE_PROJECT_STORE_UID=", env)
        self.assertIn("NEXBRIDGE_PROJECT_STORE_EXECUTOR_SOCKET=", env)
        self.assertIn("NEXBRIDGE_GRANT_PUBLIC_KEY_FILE=", env)
        self.assertNotIn("NEXBRIDGE_PROJECT_ROOT=", env)


if __name__ == "__main__":
    unittest.main()
