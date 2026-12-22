from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.service_runtime import SystemManagerExecutorSandbox


class SystemManagerExecutorSandboxTest(unittest.TestCase):
    def _sandbox(self, root: Path) -> SystemManagerExecutorSandbox:
        projects = root / "projects"
        projects.mkdir()
        for name in ("alpha", "beta"):
            project = projects / name
            project.mkdir()
            (project / "package.json").write_text('{"scripts":{"test":"python -m unittest"}}', encoding="utf-8")
        cache = root / "cache"
        cache.mkdir(mode=0o700)
        hidden = root / "private"
        hidden.mkdir(mode=0o700)
        sandbox = object.__new__(SystemManagerExecutorSandbox)
        sandbox.cache_root = cache.resolve()
        sandbox.inaccessible_paths = (hidden.resolve(),)
        sandbox.granted_root = projects.resolve()
        sandbox.granted_projects = frozenset({"alpha", "beta"})
        sandbox.helper_path = Path("/usr/local/libexec/nexbridge-executor-sandbox")
        sandbox.sudo_path = Path("/usr/bin/sudo")
        return sandbox

    def test_privileged_helper_source_compiles_and_has_fixed_verify_mode(self):
        helper = Path(__file__).parents[1] / "packaging" / "nexbridge-executor-sandbox"
        source = helper.read_text(encoding="utf-8")
        compile(source, str(helper), "exec")
        self.assertIn('sys.argv[1]=="--verify"', source)
        self.assertIn('"--system"', source)
        self.assertIn('"NoNewPrivileges=yes"', source)
        self.assertIn('"PrivateUsers=yes"', source)
        self.assertIn('"ProtectSystem=strict"', source)
        self.assertIn('"InaccessiblePaths="', source)
        self.assertNotIn('"--user"', source)

    def test_commands_use_only_root_owned_helper_and_never_user_manager(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sandbox = self._sandbox(root)
            command = sandbox(
                ["/usr/bin/python3", "-c", "print('approved; still one argv item')"],
                root / "projects" / "alpha",
                {"DBUS_SESSION_BUS_ADDRESS": "must-not-cross-boundary"},
            )
            self.assertEqual(command[:3], [
                "/usr/bin/sudo", "-n", "/usr/local/libexec/nexbridge-executor-sandbox"
            ])
            self.assertEqual(command[3:5], ["--project", str((root / "projects" / "alpha").resolve())])
            self.assertIn("--cache", command)
            self.assertIn("--", command)
            self.assertEqual(command[-2:], ["-c", "print('approved; still one argv item')"])
            self.assertNotIn("--user", command)
            self.assertFalse(any(item.startswith("--property=") for item in command))

    def test_preflight_uses_fixed_verify_mode_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sandbox = self._sandbox(root)
            with patch(
                "nexbridge_agent.service_runtime.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, b"", b""),
            ) as run:
                sandbox.verify(root / "projects" / "alpha")
            command = run.call_args.args[0]
            self.assertEqual(command[:3], [
                "/usr/bin/sudo", "-n", "/usr/local/libexec/nexbridge-executor-sandbox"
            ])
            self.assertEqual(command[3:], [
                "--verify", "--project", str((root / "projects" / "alpha").resolve()),
                "--cache", str(sandbox.cache_for(root / "projects" / "alpha")),
            ])
            self.assertNotIn("--user", command)
            environment = run.call_args.kwargs["env"]
            self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", environment)
            self.assertNotIn("XDG_RUNTIME_DIR", environment)

    def test_preflight_rejection_prevents_runtime_startup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sandbox = self._sandbox(root)
            with patch(
                "nexbridge_agent.service_runtime.subprocess.run",
                return_value=subprocess.CompletedProcess([], 126, b"", b"policy rejected"),
            ):
                with self.assertRaisesRegex(RuntimeError, "system-manager sandbox"):
                    sandbox.verify(root / "projects" / "alpha")


if __name__ == "__main__":
    unittest.main()
