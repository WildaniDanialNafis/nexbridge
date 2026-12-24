import ctypes
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent import landlock_exec


class LandlockPolicyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.cache = self.root / "cache"
        self.project.mkdir()
        self.cache.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_applies_rules_to_project_and_cache_and_restricts_self(self):
        calls = []
        ruleset_fds = []

        def fake_syscall(number, *args):
            calls.append((number, args))
            if number == landlock_exec._LANDLOCK_CREATE_RULESET and args[2].value == landlock_exec._LANDLOCK_CREATE_RULESET_VERSION:
                return 5
            if number == landlock_exec._LANDLOCK_CREATE_RULESET:
                ruleset_fd = os.open(os.devnull, os.O_RDONLY)
                ruleset_fds.append(ruleset_fd)
                return ruleset_fd
            return 0

        with patch.object(landlock_exec, "_syscall", side_effect=fake_syscall), patch.object(
            landlock_exec._LIBC, "prctl", return_value=0
        ):
            abi = landlock_exec.apply_filesystem_policy(self.project, self.cache)

        self.assertEqual(abi, 5)
        self.assertEqual([number for number, _args in calls], [444, 444, 445, 445, 446])
        self.assertEqual(calls[0][1][2].value, 1)
        ruleset_attr = ctypes.cast(calls[1][1][0], ctypes.POINTER(landlock_exec._RulesetAttr)).contents
        self.assertTrue(ruleset_attr.handled_access_fs & landlock_exec._ACCESS_FS_IOCTL_DEV)
        path_attr = ctypes.cast(
            calls[2][1][2], ctypes.POINTER(landlock_exec._PathBeneathAttr)
        ).contents
        self.assertFalse(path_attr.allowed_access & landlock_exec._ACCESS_FS_IOCTL_DEV)
        self.assertEqual(path_attr.allowed_access, landlock_exec._WRITE_ACCESS)
        self.assertEqual(calls[-1][1][0], ruleset_fds[0])
        with self.assertRaises(OSError):
            os.fstat(ruleset_fds[0])

    def test_rejects_kernel_without_required_landlock_abi(self):
        with patch.object(landlock_exec, "_landlock_abi", return_value=4):
            with self.assertRaisesRegex(RuntimeError, "ABI 4 tidak cukup"):
                landlock_exec.apply_filesystem_policy(self.project, self.cache)

    def test_rejects_unavailable_landlock_kernel(self):
        with patch.object(
            landlock_exec, "_landlock_abi",
            side_effect=RuntimeError("Kernel tidak menyediakan Landlock"),
        ):
            with self.assertRaisesRegex(RuntimeError, "tidak menyediakan"):
                landlock_exec.apply_filesystem_policy(self.project, self.cache)

    def test_rejects_overlapping_paths(self):
        nested_cache = self.project / "nested"
        nested_cache.mkdir()
        with self.assertRaisesRegex(RuntimeError, "tidak boleh saling mencakup"):
            landlock_exec.apply_filesystem_policy(self.project, nested_cache)

    def test_refuses_non_linux_platform(self):
        with patch.object(landlock_exec.sys, "platform", "darwin"):
            with self.assertRaisesRegex(RuntimeError, "hanya didukung pada Linux"):
                landlock_exec.apply_filesystem_policy(self.project, self.cache)

    def test_command_parser_requires_an_executable(self):
        with self.assertRaisesRegex(RuntimeError, "Perintah sandbox tidak valid"):
            landlock_exec._parse_arguments([
                "--project", str(self.project), "--cache", str(self.cache), "--",
            ])


if __name__ == "__main__":
    unittest.main()
