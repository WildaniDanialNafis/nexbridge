from __future__ import annotations

import errno
import os
import subprocess
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexbridge_agent.service_runtime import (
    ExecutorCommandSandbox,
    build_executor_sandbox_command,
    load_grant_key,
    load_public_grant_key,
    parse_project_names,
    parse_uid,
    reject_extended_acl,
    require_distinct_project_store_uids,
    require_distinct_service_uids,
    validate_account_groups,
    validate_agent_metadata_mount,
    validate_agent_project_root,
    validate_named_group_id,
    validate_project_root,
    validate_service_identity,
)


class ServiceRuntimeConfigTest(unittest.TestCase):
    def test_parse_uid_accepts_only_canonical_nonnegative_decimal(self):
        self.assertEqual(parse_uid("NEXBRIDGE_AGENT_UID", "1001"), 1001)
        for value in ("", "-1", "+1", "01", "1.0", " 1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_uid("NEXBRIDGE_AGENT_UID", value)

    def test_project_names_are_explicit_unique_and_safe(self):
        self.assertEqual(parse_project_names("alpha,beta-app"), frozenset({"alpha", "beta-app"}))
        for value in ("", "alpha,,beta", "alpha,alpha", "../secret", "alpha/beta", "alpha\\\\beta", "."):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_project_names(value)

    def test_protected_service_paths_reject_extended_posix_acls(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            with patch(
                "nexbridge_agent.service_runtime.os.getxattr",
                side_effect=OSError(errno.ENODATA, "no ACL"),
            ):
                reject_extended_acl(path, "test path")
            with patch(
                "nexbridge_agent.service_runtime.os.getxattr",
                return_value=b"unexpected-acl",
            ):
                with self.assertRaises(PermissionError):
                    reject_extended_acl(path, "test path")

    def test_service_account_groups_enforce_privilege_separation(self):
        gids = {
            "nexbridge-approval": 100,
            "nexbridge-project-read": 101,
            "nexbridge-project-write": 102,
            "nexbridge-workspace": 103,
            "nexbridge-executor-rpc": 104,
        }
        groups = [
            SimpleNamespace(gr_gid=100, gr_mem=["owner"]),
            SimpleNamespace(gr_gid=101, gr_mem=[]),
            SimpleNamespace(gr_gid=102, gr_mem=[]),
            SimpleNamespace(gr_gid=103, gr_mem=["executor"]),
            SimpleNamespace(gr_gid=104, gr_mem=["executor", "owner"]),
        ]
        executor = SimpleNamespace(pw_name="executor", pw_gid=200)
        with (
            patch("nexbridge_agent.service_runtime.pwd.getpwuid", return_value=executor),
            patch("nexbridge_agent.service_runtime.grp.getgrall", return_value=groups),
            patch(
                "nexbridge_agent.service_runtime.grp.getgrnam",
                side_effect=lambda name: SimpleNamespace(gr_gid=gids[name]),
            ),
        ):
            validate_account_groups(
                1002,
                required_groups={"nexbridge-workspace", "nexbridge-executor-rpc"},
                forbidden_groups={"nexbridge-approval", "nexbridge-project-read", "nexbridge-project-write"},
            )
            with patch(
                "nexbridge_agent.service_runtime.grp.getgrall",
                return_value=[*groups, SimpleNamespace(gr_gid=102, gr_mem=["executor"])],
            ):
                with self.assertRaises(PermissionError):
                    validate_account_groups(1002, forbidden_groups={"nexbridge-project-write"})
            with patch(
                "nexbridge_agent.service_runtime.grp.getgrall",
                return_value=[*groups, SimpleNamespace(gr_gid=100, gr_mem=["executor"])],
            ):
                with self.assertRaises(PermissionError):
                    validate_account_groups(1002, forbidden_groups={"nexbridge-approval"})
            with self.assertRaises(PermissionError):
                validate_account_groups(1002, required_groups={"nexbridge-approval"})
            self.assertEqual(validate_named_group_id("nexbridge-approval", 100), 100)
            self.assertEqual(validate_named_group_id("nexbridge-executor-rpc", 104), 104)
            with self.assertRaises(PermissionError):
                validate_named_group_id("nexbridge-approval", 101)

    def test_service_uids_must_be_distinct_and_non_root(self):
        require_distinct_service_uids(agent_uid=1001, broker_uid=1000, executor_uid=1002)
        for values in (
            (0, 1000, 1002),
            (1001, 1001, 1002),
            (1001, 1000, 1000),
            (-1, 1000, 1002),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                require_distinct_service_uids(
                    agent_uid=values[0], broker_uid=values[1], executor_uid=values[2]
                )

    def test_project_store_identity_is_distinct_and_non_root(self):
        require_distinct_project_store_uids(
            project_store_uid=1003, agent_uid=1001, broker_uid=1000, executor_uid=1002
        )
        for values in (
            (0, 1001, 1000, 1002),
            (1003, 1003, 1000, 1002),
            (1003, 1001, 1001, 1002),
            (1003, 1001, 1000, 1000),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                require_distinct_project_store_uids(
                    project_store_uid=values[0],
                    agent_uid=values[1],
                    broker_uid=values[2],
                    executor_uid=values[3],
                )

    def test_runtime_identity_requires_exact_non_root_uid(self):
        validate_service_identity("executor", expected_uid=1002, current_uid=1002)
        validate_service_identity("project-store", expected_uid=1003, current_uid=1003)
        for role, expected, current in (
            ("executor", 1002, 0),
            ("executor", 1002, 1001),
            ("broker", 1000, 1002),
        ):
            with self.subTest(role=role, expected=expected, current=current), self.assertRaises(PermissionError):
                validate_service_identity(role, expected_uid=expected, current_uid=current)

    def test_project_root_requires_explicit_regular_projects_and_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "projects"
            root.mkdir()
            project = root / "alpha"
            project.mkdir()
            (project / "package.json").write_text('{"scripts":{"test":"echo ok"}}', encoding="utf-8")
            self.assertEqual(validate_project_root(root, {"alpha"}), root.resolve())
            (root / "beta").mkdir()
            with self.assertRaises(ValueError):
                validate_project_root(root, {"beta"})
            (root / "beta" / "package.json").symlink_to(project / "package.json")
            with self.assertRaises(ValueError):
                validate_project_root(root, {"beta"})

    def test_agent_project_root_requires_metadata_only_read_access_and_no_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "projects"
            root.mkdir()
            project = root / "alpha"
            project.mkdir()
            manifest = project / "package.json"
            manifest.write_text("{}")
            with self.assertRaises(PermissionError):
                validate_agent_project_root(root, {"alpha"}, expected_owner_uid=os.getuid(), expected_gid=os.getgid())
            manifest.chmod(0o440)
            project.chmod(0o510)
            root.chmod(0o550)
            try:
                self.assertEqual(validate_agent_project_root(root, {"alpha"}, expected_owner_uid=os.getuid(), expected_gid=os.getgid()), root.resolve())
            finally:
                root.chmod(0o755)
                project.chmod(0o755)
                manifest.chmod(0o644)

    def test_agent_requires_readonly_bind_mount_of_metadata_mirror(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "metadata"
            target = root / "projects"
            source.mkdir()
            target.mkdir()
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                f"42 1 0:1 {source} {target} ro,relatime shared:1 - ext4 /dev/test ro\n",
                encoding="utf-8",
            )
            validate_agent_metadata_mount(target, source, mountinfo_path=mountinfo)
            mountinfo.write_text(
                f"42 1 0:1 {source} {target} rw,relatime shared:1 - ext4 /dev/test rw\n",
                encoding="utf-8",
            )
            with self.assertRaises(PermissionError):
                validate_agent_metadata_mount(target, source, mountinfo_path=mountinfo)
            mountinfo.write_text(
                f"42 1 0:1 {root / 'other'} {target} ro,relatime shared:1 - ext4 /dev/test ro\n",
                encoding="utf-8",
            )
            with self.assertRaises(PermissionError):
                validate_agent_metadata_mount(target, source, mountinfo_path=mountinfo)

    def test_grant_key_requires_root_owned_group_readonly_regular_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "grant.key"
            path.write_bytes(b"k" * 32)
            os.chmod(path.parent, 0o750)
            os.chmod(path, 0o640)
            os.chown(path, os.getuid(), os.getgid())
            self.assertEqual(
                load_grant_key(path, expected_gid=os.getgid(), expected_owner_uid=os.getuid()),
                b"k" * 32,
            )
            os.chmod(path, 0o660)
            with self.assertRaises(PermissionError):
                load_grant_key(path, expected_gid=os.getgid(), expected_owner_uid=os.getuid())
            os.chmod(path, 0o640)
            symlink = Path(temporary) / "alias.key"
            symlink.symlink_to(path)
            with self.assertRaises(PermissionError):
                load_grant_key(symlink, expected_gid=os.getgid(), expected_owner_uid=os.getuid())

    def test_public_grant_key_requires_root_published_readonly_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            directory.chmod(0o755)
            key = directory / "grant-public.key"
            key.write_bytes(b"p" * 32)
            key.chmod(0o644)
            self.assertEqual(
                load_public_grant_key(key, expected_owner_uid=os.getuid(), expected_gid=os.getgid()),
                b"p" * 32,
            )
            key.chmod(0o664)
            with self.assertRaises(PermissionError):
                load_public_grant_key(key, expected_owner_uid=os.getuid(), expected_gid=os.getgid())

    def test_executor_sandbox_object_uses_private_cache_and_hidden_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            cache_root = root / "cache-root"
            hidden = root / "private"
            for path in (project, cache_root, hidden):
                path.mkdir(mode=0o700)
            sandbox = ExecutorCommandSandbox(
                cache_root=cache_root,
                inaccessible_paths=[hidden],
                systemd_run="/usr/bin/systemd-run",
            )
            command = sandbox(["/usr/bin/node", "--version"], project, {"PATH": "/usr/bin"})
            self.assertIn("--user", command)
            self.assertTrue(any(str(sandbox.cache_for(project)) in item for item in command))
            self.assertTrue(any(str(hidden) in item for item in command))

    def test_executor_sandbox_hides_other_granted_projects_and_caches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project_root = root / "projects"
            project_root.mkdir()
            alpha = project_root / "alpha"
            beta = project_root / "beta"
            alpha.mkdir()
            beta.mkdir()
            (alpha / "package.json").write_text("{}")
            (beta / "package.json").write_text("{}")
            cache_root = root / "cache-root"
            cache_root.mkdir(mode=0o700)
            hidden = root / "private"
            hidden.mkdir(mode=0o700)
            sandbox = ExecutorCommandSandbox(
                cache_root=cache_root,
                inaccessible_paths=[hidden],
                systemd_run="/usr/bin/systemd-run",
                granted_root=project_root,
                granted_projects={"alpha", "beta"},
            )
            command = sandbox(["/usr/bin/node", "--version"], alpha, {})
            inaccessible = next(item for item in command if item.startswith("--property=InaccessiblePaths="))
            self.assertIn(str(beta), inaccessible)
            self.assertIn(str(sandbox.cache_for(beta)), inaccessible)
            with self.assertRaises(PermissionError):
                sandbox(["/usr/bin/node", "--version"], root, {})

    def test_executor_sandbox_hides_authority_state_and_limits_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            cache = root / "cache"
            key_dir = root / "etc-nexbridge"
            state_dir = root / "executor-state"
            runtime_dir = root / "executor-runtime"
            for path in (project, cache, key_dir, state_dir, runtime_dir):
                path.mkdir()
            command = build_executor_sandbox_command(
                ["/usr/bin/node", "--version"],
                project_path=project,
                cache_path=cache,
                inaccessible_paths=[key_dir, state_dir, runtime_dir],
                systemd_run="/usr/bin/systemd-run",
            )
            joined = " ".join(command)
            self.assertIn("PrivateUsers=yes", joined)
            self.assertIn("NoNewPrivileges=yes", joined)
            self.assertIn("ProtectHome=yes", joined)
            self.assertIn(str(project), joined)
            self.assertIn(str(cache), joined)
            for hidden in (key_dir, state_dir, runtime_dir):
                self.assertIn(str(hidden), joined)
            self.assertNotIn("sudo", joined)
            with self.assertRaises(ValueError):
                build_executor_sandbox_command(
                    ["/usr/bin/node", "--version"],
                    project_path=project,
                    cache_path=cache,
                    inaccessible_paths=[project],
                    systemd_run="/usr/bin/systemd-run",
                )


    def test_systemd_scope_applies_required_properties(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            cache_root = root / "cache"
            hidden = root / "authority"
            project.mkdir()
            cache_root.mkdir(mode=0o700)
            hidden.mkdir()
            sandbox = ExecutorCommandSandbox(
                cache_root=cache_root,
                inaccessible_paths=[hidden],
                systemd_run="/usr/bin/systemd-run",
            )
            with patch(
                "nexbridge_agent.service_runtime.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, b"", b""),
            ) as run:
                sandbox.verify(project)
            command = run.call_args.args[0]
            properties = {
                argument.removeprefix("--property=")
                for argument in command
                if argument.startswith("--property=")
            }
            self.assertTrue({
                "NoNewPrivileges=yes",
                "PrivateUsers=yes",
                "ProtectSystem=strict",
                "ProtectHome=yes",
                "PrivateTmp=yes",
                "PrivateDevices=yes",
                "ProtectKernelTunables=yes",
                "ProtectKernelModules=yes",
                "ProtectControlGroups=yes",
                "RestrictSUIDSGID=yes",
                "LockPersonality=yes",
                "RestrictRealtime=yes",
                "ProtectProc=invisible",
                "ProcSubset=pid",
                "RestrictNamespaces=yes",
                "UnsetEnvironment=XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS",
                "UMask=0077",
            }.issubset(properties))
            self.assertIn(f"ReadWritePaths={project.resolve()} {sandbox.cache_for(project)}", properties)
            self.assertTrue(any(item.startswith("InaccessiblePaths=") for item in properties))

    def test_systemd_sandbox_fails_closed_when_host_rejects_required_property(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            cache_root = root / "cache"
            hidden = root / "authority"
            hidden.mkdir()
            sandbox = ExecutorCommandSandbox(
                cache_root=cache_root,
                inaccessible_paths=[hidden],
                systemd_run="/usr/bin/systemd-run",
            )
            with patch(
                "nexbridge_agent.service_runtime.subprocess.run",
                return_value=subprocess.CompletedProcess([], 1, b"", b"Unknown assignment PrivateDevices=yes"),
            ):
                with self.assertRaisesRegex(RuntimeError, "sandbox preflight failed"):
                    sandbox.verify(project)

if __name__ == "__main__":
    unittest.main()
