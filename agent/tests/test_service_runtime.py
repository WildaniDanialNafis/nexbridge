from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexbridge_agent.service_runtime import (
    parse_env_file_text,
    _write_executor_instance_file,
    load_executor_instance_id,
    load_grant_key,
    parse_runtime_values,
    require_controlling_tty,
    require_systemd_unit,
    validate_executor_socket_metadata,
    validate_project_access,
    validate_protected_file_metadata,
    validate_service_identity,
)


class RuntimeConfigParsingTests(unittest.TestCase):
    def test_env_parser_accepts_plain_values_and_comments(self):
        self.assertEqual(
            parse_env_file_text(
                "# runtime\nNEXBRIDGE_AGENT_UID=1101\nNEXBRIDGE_PROJECT_ROOT=/srv/nexbridge/projects\n",
                allowed_keys={"NEXBRIDGE_AGENT_UID", "NEXBRIDGE_PROJECT_ROOT"},
            ),
            {
                "NEXBRIDGE_AGENT_UID": "1101",
                "NEXBRIDGE_PROJECT_ROOT": "/srv/nexbridge/projects",
            },
        )

    def test_env_parser_rejects_duplicate_unknown_and_shell_syntax(self):
        invalid = (
            "NEXBRIDGE_AGENT_UID=1101\nNEXBRIDGE_AGENT_UID=1102\n",
            "UNEXPECTED=value\n",
            "NEXBRIDGE_AGENT_UID=$(id)\n",
            "NEXBRIDGE_AGENT_UID='1101'\n",
            "export NEXBRIDGE_AGENT_UID=1101\n",
        )
        for content in invalid:
            with self.subTest(content=content), self.assertRaises(ValueError):
                parse_env_file_text(content, allowed_keys={"NEXBRIDGE_AGENT_UID"})

    def test_runtime_values_require_explicit_distinct_non_root_uids(self):
        values = {
            "NEXBRIDGE_AGENT_UID": "1101",
            "NEXBRIDGE_BROKER_UID": "1102",
            "NEXBRIDGE_EXECUTOR_UID": "1103",
            "NEXBRIDGE_SHARED_GID": "1200",
            "NEXBRIDGE_PROJECT_ROOT": "/srv/nexbridge/projects",
            "NEXBRIDGE_ALLOWED_PROJECTS": "alpha,beta",
            "NEXBRIDGE_GRANT_KEY_FILE": "/etc/nexbridge/grant.key",
            "NEXBRIDGE_EXECUTOR_INSTANCE_FILE": "/run/nexbridge/executor.instance",
            "NEXBRIDGE_BROKER_SOCKET": "@nexbridge-agent-broker",
        }
        config = parse_runtime_values(values)
        self.assertEqual(config.agent_uid, 1101)
        self.assertEqual(config.broker_uid, 1102)
        self.assertEqual(config.executor_uid, 1103)
        self.assertEqual(config.shared_gid, 1200)
        self.assertEqual(config.allowed_projects, frozenset({"alpha", "beta"}))
        spaced = dict(values)
        spaced["NEXBRIDGE_ALLOWED_PROJECTS"] = "alpha, project with spaces"
        self.assertEqual(
            parse_runtime_values(spaced).allowed_projects,
            frozenset({"alpha", "project with spaces"}),
        )

        for field, bad in (
            ("NEXBRIDGE_AGENT_UID", "0"),
            ("NEXBRIDGE_BROKER_UID", "1101"),
            ("NEXBRIDGE_EXECUTOR_UID", "not-a-number"),
            ("NEXBRIDGE_SHARED_GID", "0"),
            ("NEXBRIDGE_ALLOWED_PROJECTS", ""),
            ("NEXBRIDGE_EXECUTOR_INSTANCE_FILE", "/tmp/instance-id"),
            ("NEXBRIDGE_BROKER_SOCKET", "/tmp/broker.sock"),
        ):
            changed = dict(values)
            changed[field] = bad
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                parse_runtime_values(changed)


class RuntimeConfigFileTests(unittest.TestCase):
    def test_executor_instance_file_is_atomically_replaced_with_group_read_only_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            runtime.mkdir()
            os.chmod(runtime, 0o750)
            target = runtime / "executor.instance"
            gid = os.getegid()
            first = "a" * 64
            second = "b" * 64
            _write_executor_instance_file(target, first, shared_gid=gid)
            metadata = target.stat()
            self.assertEqual(target.read_text(encoding="ascii"), first)
            self.assertEqual(metadata.st_uid, os.geteuid())
            self.assertEqual(metadata.st_gid, gid)
            self.assertEqual(stat.S_IMODE(metadata.st_mode), 0o640)
            self.assertEqual(metadata.st_nlink, 1)
            _write_executor_instance_file(target, second, shared_gid=gid)
            self.assertEqual(target.read_text(encoding="ascii"), second)

    def test_broker_loads_executor_instance_id_from_executor_owned_group_file(self):
        instance_id = "a" * 64
        with patch(
            "nexbridge_agent.service_runtime._read_open_file",
            return_value=(instance_id.encode("ascii"), SimpleNamespace(st_gid=1200)),
        ) as read:
            loaded = load_executor_instance_id(
                Path("/run/nexbridge/executor.instance"),
                expected_gid=1200,
                expected_owner_uid=1103,
            )
        self.assertEqual(loaded, instance_id)
        self.assertEqual(read.call_args.kwargs["expected_owner_uid"], 1103)
        self.assertEqual(read.call_args.kwargs["expected_gid"], 1200)

        for invalid_id in (b"not-an-instance-id", (b"a" * 63) + b"-"):
            with patch(
                "nexbridge_agent.service_runtime._read_open_file",
                return_value=(invalid_id, SimpleNamespace(st_gid=1200)),
            ):
                with self.subTest(invalid_id=invalid_id), self.assertRaises(PermissionError):
                    load_executor_instance_id(
                        Path("/run/nexbridge/executor.instance"),
                        expected_gid=1200,
                        expected_owner_uid=1103,
                    )

    def test_load_runtime_config_requires_file_group_to_match_shared_gid(self):
        content = (
            "NEXBRIDGE_AGENT_UID=1101\n"
            "NEXBRIDGE_BROKER_UID=1102\n"
            "NEXBRIDGE_EXECUTOR_UID=1103\n"
            "NEXBRIDGE_SHARED_GID=1200\n"
            "NEXBRIDGE_PROJECT_ROOT=/var/lib/nexbridge/projects\n"
            "NEXBRIDGE_ALLOWED_PROJECTS=alpha\n"
            "NEXBRIDGE_GRANT_KEY_FILE=/etc/nexbridge/grant.key\n"
            "NEXBRIDGE_EXECUTOR_INSTANCE_FILE=/run/nexbridge/executor.instance\n"
            "NEXBRIDGE_BROKER_SOCKET=@nexbridge-agent-broker\n"
        ).encode()
        with patch(
            "nexbridge_agent.service_runtime._read_open_file",
            return_value=(content, SimpleNamespace(st_gid=1200)),
        ):
            from nexbridge_agent.service_runtime import load_runtime_config
            config = load_runtime_config(Path("/etc/nexbridge/runtime.env"))
            self.assertEqual(config.shared_gid, 1200)
        with patch(
            "nexbridge_agent.service_runtime._read_open_file",
            return_value=(content, SimpleNamespace(st_gid=1201)),
        ):
            from nexbridge_agent.service_runtime import load_runtime_config
            with self.assertRaises(PermissionError):
                load_runtime_config(Path("/etc/nexbridge/runtime.env"))


class RuntimeEntrypointTests(unittest.TestCase):
    def test_broker_and_executor_modules_import_without_starting_services(self):
        from nexbridge_agent import broker_main, executor_main

        self.assertTrue(callable(broker_main.main))
        self.assertTrue(callable(executor_main.main))

    def test_entrypoints_bind_owner_and_executor_identity_boundaries(self):
        root = Path(__file__).resolve().parents[2]
        broker = (root / "agent/nexbridge_agent/broker_main.py").read_text(encoding="utf-8")
        executor = (root / "agent/nexbridge_agent/executor_main.py").read_text(encoding="utf-8")
        self.assertIn("load_executor_instance_id(", broker)
        self.assertIn("validate_executor_socket_file(", broker)
        self.assertIn("require_controlling_tty()", broker)
        self.assertIn("secrets.token_hex(32)", executor)
        self.assertIn("write_executor_instance_id(", executor)
        self.assertIn('require_systemd_unit("nexbridge-executor.service")', executor)
        self.assertIn('Path(f"/run/nexbridge/executor-{instance_id}.sock")', executor)
        self.assertIn('f"/run/nexbridge/executor-{instance_id}.sock"', broker)
        self.assertIn("socket_mode=0o660", executor)
        self.assertIn("socket_gid=config.shared_gid", executor)


class SystemdTemplateTests(unittest.TestCase):
    def test_agent_and_executor_units_use_distinct_hardened_identities(self):
        root = Path(__file__).resolve().parents[2]
        agent = (root / "packaging/systemd/nexbridge-agent.service").read_text(encoding="utf-8")
        executor = (root / "packaging/systemd/nexbridge-executor.service").read_text(encoding="utf-8")
        self.assertIn("User=nexbridge-agent", agent)
        self.assertIn("User=nexbridge-executor", executor)
        for content in (agent, executor):
            self.assertIn("NoNewPrivileges=yes", content)
            self.assertIn("ProtectSystem=strict", content)
            self.assertIn("ProtectHome=yes", content)
            self.assertIn("CapabilityBoundingSet=", content)
        self.assertIn("ReadOnlyPaths=/opt/nexbridge /var/lib/nexbridge/projects", agent)
        self.assertIn("ReadWritePaths=/var/lib/nexbridge/projects", executor)
        self.assertIn("SupplementaryGroups=nexbridge-shared", executor)
        self.assertNotIn("SupplementaryGroups=nexbridge-shared", agent)
        self.assertFalse((root / "packaging/systemd/nexbridge-broker.service").exists())

    def test_interactive_broker_launcher_requires_a_terminal_and_dedicated_uid(self):
        root = Path(__file__).resolve().parents[2]
        script = (root / "scripts/run-broker-console.sh").read_text(encoding="utf-8")
        self.assertIn("! -t 0", script)
        self.assertIn("sudo -u nexbridge-broker", script)
        self.assertIn("broker_main", script)


class RuntimeBoundaryTests(unittest.TestCase):
    def test_service_identity_requires_expected_non_root_uid_and_shared_group(self):
        validate_service_identity(
            role="broker",
            current_uid=1102,
            current_groups={1102, 1200},
            agent_uid=1101,
            broker_uid=1102,
            executor_uid=1103,
            shared_gid=1200,
        )
        validate_service_identity(
            role="agent",
            current_uid=1101,
            current_groups={1101},
            agent_uid=1101,
            broker_uid=1102,
            executor_uid=1103,
            shared_gid=1200,
        )
        with self.assertRaises(PermissionError):
            validate_service_identity(
                role="agent",
                current_uid=0,
                current_groups={0, 1200},
                agent_uid=1101,
                broker_uid=1102,
                executor_uid=1103,
                shared_gid=1200,
            )
        with self.assertRaises(PermissionError):
            validate_service_identity(
                role="agent",
                current_uid=1101,
                current_groups={1101, 1200},
                agent_uid=1101,
                broker_uid=1102,
                executor_uid=1103,
                shared_gid=1200,
            )
        with self.assertRaises(PermissionError):
            validate_service_identity(
                role="executor",
                current_uid=1102,
                current_groups={1102, 1200},
                agent_uid=1101,
                broker_uid=1102,
                executor_uid=1103,
                shared_gid=1200,
            )

    def test_grant_key_loader_rejects_symlinked_path_components(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "real"
            target.mkdir()
            link = Path(temporary) / "alias"
            link.symlink_to(target, target_is_directory=True)
            with self.assertRaises(PermissionError):
                load_grant_key(link / "grant.key", expected_gid=1200)

    def test_executor_socket_metadata_requires_exact_owner_group_and_modes(self):
        parent = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o750,
            st_uid=1103,
            st_gid=1200,
        )
        sock = SimpleNamespace(
            st_mode=stat.S_IFSOCK | 0o660,
            st_uid=1103,
            st_gid=1200,
            st_nlink=1,
        )
        validate_executor_socket_metadata(parent, sock, expected_uid=1103, expected_gid=1200)
        invalid_pairs = (
            (SimpleNamespace(**{**parent.__dict__, "st_mode": stat.S_IFDIR | 0o770}), sock),
            (SimpleNamespace(**{**parent.__dict__, "st_uid": 1102}), sock),
            (parent, SimpleNamespace(**{**sock.__dict__, "st_mode": stat.S_IFSOCK | 0o666})),
            (parent, SimpleNamespace(**{**sock.__dict__, "st_gid": 1201})),
            (parent, SimpleNamespace(**{**sock.__dict__, "st_nlink": 2})),
        )
        for bad_parent, bad_socket in invalid_pairs:
            with self.subTest(parent=bad_parent, socket=bad_socket), self.assertRaises(PermissionError):
                validate_executor_socket_metadata(
                    bad_parent,
                    bad_socket,
                    expected_uid=1103,
                    expected_gid=1200,
                )

    def test_protected_file_metadata_requires_root_shared_group_regular_single_link_0640(self):
        valid = SimpleNamespace(
            st_mode=stat.S_IFREG | 0o640,
            st_uid=0,
            st_gid=1200,
            st_nlink=1,
            st_size=64,
        )
        validate_protected_file_metadata(valid, expected_gid=1200)
        for changes in (
            {"st_mode": stat.S_IFLNK | 0o640},
            {"st_uid": 1102},
            {"st_gid": 1201},
            {"st_nlink": 2},
            {"st_mode": stat.S_IFREG | 0o644},
            {"st_mode": stat.S_IFREG | 0o660},
            {"st_size": 0},
            {"st_size": 20000},
        ):
            bad = SimpleNamespace(**{**valid.__dict__, **changes})
            with self.subTest(changes=changes), self.assertRaises(PermissionError):
                validate_protected_file_metadata(bad, expected_gid=1200)

    def test_project_grants_are_immediate_regular_projects_and_access_is_role_specific(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "projects"
            root.mkdir()
            project = root / "alpha"
            project.mkdir()
            (project / "package.json").write_text('{"scripts":{"build":"echo ok"}}', encoding="utf-8")
            def executor_access(path, mode, **_kwargs):
                candidate = Path(path)
                if candidate == root:
                    return mode != os.W_OK
                if candidate == project:
                    return True
                return mode == os.R_OK

            with patch("nexbridge_agent.service_runtime.os.access", side_effect=executor_access) as access:
                validate_project_access(root, {"alpha"}, role="executor")
                self.assertTrue(access.called)
            with patch("nexbridge_agent.service_runtime.os.access", return_value=False):
                with self.assertRaises(PermissionError):
                    validate_project_access(root, {"alpha"}, role="executor")
            with patch("nexbridge_agent.service_runtime.os.access", side_effect=lambda p, m, **kw: m != os.W_OK):
                validate_project_access(root, {"alpha"}, role="agent")
            (root / "outside").mkdir()
            with patch("nexbridge_agent.service_runtime.os.access", return_value=True):
                with self.assertRaises(PermissionError):
                    validate_project_access(root, {"outside"}, role="broker")
            (project / "package.json").unlink()
            (project / "package.json").symlink_to(project / "missing.json")
            with patch("nexbridge_agent.service_runtime.os.access", return_value=True):
                with self.assertRaises(PermissionError):
                    validate_project_access(root, {"alpha"}, role="executor")

    def test_production_service_requires_its_exact_systemd_cgroup(self):
        with tempfile.TemporaryDirectory() as temporary:
            cgroup = Path(temporary) / "cgroup"
            cgroup.write_text("0::/system.slice/nexbridge-agent.service\n", encoding="utf-8")
            require_systemd_unit("nexbridge-agent.service", cgroup_file=cgroup)
            with self.assertRaises(PermissionError):
                require_systemd_unit("nexbridge-executor.service", cgroup_file=cgroup)
            with self.assertRaises(ValueError):
                require_systemd_unit("nexbridge-agent", cgroup_file=cgroup)

    def test_broker_requires_controlling_tty(self):
        with patch("nexbridge_agent.service_runtime.os.open", return_value=41), patch(
            "nexbridge_agent.service_runtime.os.isatty", return_value=True
        ), patch("nexbridge_agent.service_runtime.os.close"):
            require_controlling_tty()
        with patch("nexbridge_agent.service_runtime.os.open", side_effect=OSError("no tty")):
            with self.assertRaises(RuntimeError):
                require_controlling_tty()


if __name__ == "__main__":
    unittest.main()
