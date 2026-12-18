import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from nexbridge_agent.sandbox import build_sandbox_command, cache_directory, verify_sandbox


class FakeProcess:
    def __init__(self, returncode=0, stderr=b""):
        self.pid = 12345
        self.returncode = returncode
        self.stderr = stderr

    async def communicate(self):
        return b"", self.stderr

    async def wait(self):
        return self.returncode


class SandboxCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "project with spaces"
        self.project.mkdir()
        self.cache = self.root / "cache"
        self.cache.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_builds_fail_closed_systemd_service_with_project_only_writable_paths(self):
        with patch("nexbridge_agent.sandbox.os.geteuid", return_value=1000):
            command = build_sandbox_command(
                ["/usr/bin/npm", "run", "dev"],
                self.project,
                self.cache,
                systemd_run="/usr/bin/systemd-run",
            )
        self.assertEqual(command[0], "/usr/bin/systemd-run")
        self.assertIn("--wait", command)
        self.assertIn("--pipe", command)
        self.assertIn("--collect", command)
        self.assertTrue(any(item.startswith("--unit=nexbridge-") and item.endswith(".service") for item in command))
        self.assertIn("--property=Type=exec", command)
        self.assertIn("--property=KillMode=control-group", command)
        self.assertIn("--property=TimeoutStopSec=5s", command)
        self.assertIn("--property=NoNewPrivileges=yes", command)
        self.assertNotIn("--scope", command)
        self.assertIn("--property=PrivateUsers=yes", command)
        self.assertIn("--property=ProtectSystem=strict", command)
        self.assertIn("--property=PrivateTmp=yes", command)
        self.assertIn("--property=PrivateDevices=yes", command)
        writable = next(item for item in command if item.startswith("--property=ReadWritePaths="))
        self.assertIn(str(self.project), writable)
        self.assertIn(str(self.cache), writable)
        self.assertEqual(command[command.index("--") + 1:], ["/usr/bin/npm", "run", "dev"])

    def test_refuses_to_run_without_systemd_run(self):
        with patch("nexbridge_agent.sandbox.os.geteuid", return_value=1000), patch(
            "nexbridge_agent.sandbox.shutil.which", return_value=None
        ):
            with self.assertRaisesRegex(RuntimeError, "sandbox OS wajib aktif"):
                build_sandbox_command(["true"], self.project, self.cache)

    def test_refuses_root_agent(self):
        with patch("nexbridge_agent.sandbox.os.geteuid", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "tidak boleh dijalankan sebagai root"):
                build_sandbox_command(["true"], self.project, self.cache, systemd_run="/usr/bin/systemd-run")

    def test_cache_directory_is_created_with_private_permissions(self):
        with patch("nexbridge_agent.sandbox.Path.home", return_value=self.root):
            path = cache_directory(self.project)
        self.assertTrue(path.is_dir())
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)

    def test_startup_preflight_accepts_a_verified_sandbox(self):
        async def run():
            with patch("nexbridge_agent.sandbox.cache_directory", return_value=self.cache), patch(
                "nexbridge_agent.sandbox.build_sandbox_command", return_value=["systemd-run", "--", "python3"]
            ), patch(
                "nexbridge_agent.sandbox.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=FakeProcess()),
            ) as spawn:
                await verify_sandbox(self.project)
                self.assertEqual(spawn.await_count, 1)
        import asyncio
        asyncio.run(run())

    def test_startup_preflight_rejects_an_unconfined_filesystem(self):
        async def run():
            with patch("nexbridge_agent.sandbox.cache_directory", return_value=self.cache), patch(
                "nexbridge_agent.sandbox.build_sandbox_command", return_value=["systemd-run", "--", "python3"]
            ), patch(
                "nexbridge_agent.sandbox.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=FakeProcess(returncode=42, stderr=b"write outside project succeeded")),
            ):
                with self.assertRaisesRegex(RuntimeError, "tidak aktif"):
                    await verify_sandbox(self.project)
        import asyncio
        asyncio.run(run())

    def test_startup_preflight_explains_systemd_capability_failure(self):
        async def run():
            with patch("nexbridge_agent.sandbox.cache_directory", return_value=self.cache), patch(
                "nexbridge_agent.sandbox.build_sandbox_command", return_value=["systemd-run", "--", "python3"]
            ), patch(
                "nexbridge_agent.sandbox.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=FakeProcess(returncode=218)),
            ):
                with self.assertRaisesRegex(RuntimeError, "EXIT_CAPABILITIES") as raised:
                    await verify_sandbox(self.project)
                self.assertIn("journalctl --user -b -u nexbridge-", str(raised.exception))
        import asyncio
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
