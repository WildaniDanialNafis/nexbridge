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

    def test_builds_landlock_launcher_for_project_and_cache(self):
        with patch("nexbridge_agent.sandbox.os.geteuid", return_value=1000):
            command = build_sandbox_command(["/usr/bin/npm", "run", "dev"], self.project, self.cache)
        self.assertEqual(command[0], os.sys.executable)
        self.assertEqual(Path(command[1]).name, "landlock_exec.py")
        self.assertEqual(command[2:4], ["--project", str(self.project)])
        self.assertEqual(command[4:6], ["--cache", str(self.cache)])
        self.assertEqual(command[command.index("--") + 1:], ["/usr/bin/npm", "run", "dev"])
        self.assertNotIn("systemd-run", command)

    def test_refuses_root_agent(self):
        with patch("nexbridge_agent.sandbox.os.geteuid", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "tidak boleh dijalankan sebagai root"):
                build_sandbox_command(["true"], self.project, self.cache)

    def test_refuses_overlapping_project_and_cache_paths(self):
        nested_cache = self.project / "cache"
        nested_cache.mkdir()
        with patch("nexbridge_agent.sandbox.os.geteuid", return_value=1000):
            with self.assertRaisesRegex(RuntimeError, "tidak boleh saling mencakup"):
                build_sandbox_command(["true"], self.project, nested_cache)

    def test_cache_directory_and_runtime_caches_are_private(self):
        with patch("nexbridge_agent.sandbox.Path.home", return_value=self.root):
            path = cache_directory(self.project)
        self.assertTrue(path.is_dir())
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        for name in ("tmp", "xdg", "npm", "pnpm-store", "yarn", "bun"):
            self.assertTrue((path / name).is_dir())
            self.assertEqual((path / name).stat().st_mode & 0o777, 0o700)

    def test_startup_preflight_accepts_a_verified_sandbox(self):
        async def run():
            with patch("nexbridge_agent.sandbox.cache_directory", return_value=self.cache), patch(
                "nexbridge_agent.sandbox.build_sandbox_command", return_value=["python", "landlock_exec.py"]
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
                "nexbridge_agent.sandbox.build_sandbox_command", return_value=["python", "landlock_exec.py"]
            ), patch(
                "nexbridge_agent.sandbox.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=FakeProcess(returncode=42, stderr=b"write outside project succeeded")),
            ):
                with self.assertRaisesRegex(RuntimeError, "tidak aktif"):
                    await verify_sandbox(self.project)
        import asyncio
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
