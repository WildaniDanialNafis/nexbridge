from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.project_store_runtime import load_project_store_config


class ProjectStoreRuntimeConfigTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.storage = self.root / "storage"
        self.runtime = self.root / "runtime"
        self.source.mkdir(mode=0o700)
        self.source.chmod(0o2770)
        self.storage.mkdir(mode=0o700)
        self.runtime.mkdir(mode=0o710)
        self.executor_runtime = self.root / "executor-runtime"
        self.executor_runtime.mkdir(mode=0o710)
        project = self.source / "demo"
        project.mkdir()
        (project / "package.json").write_text('{"scripts":{"test":"echo ok"}}', encoding="utf-8")
        self.project_write_gid = self.source.stat().st_gid
        self.socket_gid = self.project_write_gid + 1
        self.workspace_gid = self.project_write_gid + 2
        self.env = {
            "NEXBRIDGE_PROJECT_STORE_UID": "993",
            "NEXBRIDGE_AGENT_UID": "992",
            "NEXBRIDGE_BROKER_UID": "1000",
            "NEXBRIDGE_EXECUTOR_UID": "994",
            "NEXBRIDGE_PROJECT_STORE_SOCKET_GID": str(self.socket_gid),
            "NEXBRIDGE_WORKSPACE_GID": str(self.workspace_gid),
            "NEXBRIDGE_PROJECT_WRITE_GID": str(self.project_write_gid),
            "NEXBRIDGE_PROJECTS": "demo",
            "NEXBRIDGE_PROJECT_ROOT": str(self.source),
            "NEXBRIDGE_PROJECT_STORE_ROOT": str(self.storage),
            "NEXBRIDGE_PROJECT_STORE_SOCKET": str(self.runtime / "project-store-broker.sock"),
            "NEXBRIDGE_PROJECT_STORE_EXECUTOR_SOCKET": str(self.executor_runtime / "project-store-executor.sock"),
            "NEXBRIDGE_PROJECT_STORE_READY_MARKER": str(self.runtime / "project-store-ready"),
        }

    def tearDown(self):
        self.temporary.cleanup()

    def test_loads_explicit_runtime_configuration(self):
        config = load_project_store_config(self.env)
        self.assertEqual(config.service_uid, 993)
        self.assertEqual(config.agent_uid, 992)
        self.assertEqual(config.broker_uid, 1000)
        self.assertEqual(config.executor_uid, 994)
        self.assertEqual(config.socket_gid, self.socket_gid)
        self.assertEqual(config.workspace_gid, self.workspace_gid)
        self.assertEqual(config.project_write_gid, self.project_write_gid)
        self.assertEqual(config.allowed_projects, frozenset({"demo"}))
        self.assertEqual(config.source_root, self.source.resolve())
        self.assertEqual(config.store_root, self.storage.resolve())
        self.assertEqual(config.socket_path, self.runtime / "project-store-broker.sock")
        self.assertEqual(config.executor_socket_path, self.executor_runtime / "project-store-executor.sock")
        self.assertEqual(config.ready_marker, self.runtime / "project-store-ready")

    def test_requires_every_security_critical_setting(self):
        for name in self.env:
            with self.subTest(name=name):
                incomplete = dict(self.env)
                del incomplete[name]
                with self.assertRaises(RuntimeError):
                    load_project_store_config(incomplete)

    def test_rejects_identity_collisions_and_root_identity(self):
        for key, value in (
            ("NEXBRIDGE_PROJECT_STORE_UID", "1000"),
            ("NEXBRIDGE_PROJECT_STORE_UID", "992"),
            ("NEXBRIDGE_PROJECT_STORE_UID", "0"),
            ("NEXBRIDGE_EXECUTOR_UID", "993"),
            ("NEXBRIDGE_PROJECT_STORE_SOCKET_GID", "0"),
            ("NEXBRIDGE_WORKSPACE_GID", "0"),
            ("NEXBRIDGE_WORKSPACE_GID", str(self.socket_gid)),
            ("NEXBRIDGE_PROJECT_WRITE_GID", "0"),
            ("NEXBRIDGE_PROJECT_WRITE_GID", str(self.socket_gid)),
        ):
            with self.subTest(key=key, value=value):
                invalid = dict(self.env)
                invalid[key] = value
                with self.assertRaises(ValueError):
                    load_project_store_config(invalid)

    def test_rejects_duplicate_or_ungranted_projects(self):
        invalid = dict(self.env, NEXBRIDGE_PROJECTS="demo,demo")
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)
        invalid = dict(self.env, NEXBRIDGE_PROJECTS="missing")
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)

    def test_rejects_source_storage_overlap(self):
        invalid = dict(self.env, NEXBRIDGE_PROJECT_STORE_ROOT=str(self.source / "nested"))
        (self.source / "nested").mkdir()
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)

    def test_rejects_socket_inside_source_or_storage_tree(self):
        nested_source = self.source / "demo"
        nested_storage = self.storage / "nested"
        nested_storage.mkdir()
        for path in (
            self.source / "project-store.sock",
            nested_source / "project-store.sock",
            self.storage / "project-store.sock",
            nested_storage / "project-store.sock",
        ):
            with self.subTest(path=path):
                invalid = dict(self.env, NEXBRIDGE_PROJECT_STORE_SOCKET=str(path))
                with self.assertRaises(ValueError):
                    load_project_store_config(invalid)

    def test_rejects_shared_socket_parent_and_misplaced_readiness_marker(self):
        invalid = dict(self.env, NEXBRIDGE_PROJECT_STORE_EXECUTOR_SOCKET=str(self.runtime / "executor.sock"))
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)
        invalid = dict(self.env, NEXBRIDGE_PROJECT_STORE_READY_MARKER=str(self.executor_runtime / "ready"))
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)

    def test_rejects_relative_and_overlong_socket_paths(self):
        invalid = dict(self.env, NEXBRIDGE_PROJECT_STORE_EXECUTOR_SOCKET=str(self.runtime / "project-store-broker.sock"))
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)
        invalid = dict(self.env, NEXBRIDGE_PROJECT_STORE_SOCKET="relative.sock")
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)
        invalid = dict(self.env, NEXBRIDGE_PROJECT_STORE_SOCKET=str(self.runtime / ("x" * 120)))
        with self.assertRaises(ValueError):
            load_project_store_config(invalid)


if __name__ == "__main__":
    unittest.main()
