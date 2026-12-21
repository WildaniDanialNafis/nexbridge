import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.landlock import LandlockUnavailable, apply_workspace_landlock, landlock_abi


class LandlockTest(unittest.TestCase):
    def test_kernel_exposes_landlock_abi(self):
        if os.name != "posix":
            self.skipTest("Linux-only")
        self.assertGreaterEqual(landlock_abi(), 1)

    def test_workspace_policy_allows_workspace_and_denies_source_and_sibling(self):
        if not hasattr(os, "fork"):
            self.skipTest("Requires fork")
        with tempfile.TemporaryDirectory(prefix="nexbridge-landlock-test-") as root:
            base = Path(root)
            workspace = base / "workspace"
            source = base / "source"
            sibling = base / "sibling"
            for directory, marker in (
                (workspace, "workspace"),
                (source, "source"),
                (sibling, "sibling"),
            ):
                directory.mkdir()
                (directory / "marker").write_text(marker, encoding="utf-8")
            workspace_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            pid = os.fork()
            if pid == 0:
                try:
                    os.fchdir(workspace_fd)
                    apply_workspace_landlock(workspace_fd)
                    if Path("marker").read_text(encoding="utf-8") != "workspace":
                        os._exit(10)
                    Path("created").write_text("ok", encoding="utf-8")
                    for target in (source / "marker", sibling / "marker"):
                        try:
                            target.read_text(encoding="utf-8")
                            os._exit(11)
                        except PermissionError:
                            pass
                    try:
                        os.listdir("..")
                        os._exit(12)
                    except PermissionError:
                        pass
                    os._exit(0)
                except BaseException:
                    os._exit(13)
            os.close(workspace_fd)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            self.assertEqual((workspace / "created").read_text(encoding="utf-8"), "ok")

    def test_landlock_policy_survives_exec_with_system_runtime_read_only(self):
        if not hasattr(os, "fork"):
            self.skipTest("Requires fork")
        with tempfile.TemporaryDirectory(prefix="nexbridge-landlock-exec-") as root:
            base = Path(root)
            workspace = base / "workspace"
            source = base / "source"
            workspace.mkdir()
            source.mkdir()
            (workspace / "marker").write_text("workspace", encoding="utf-8")
            (source / "secret").write_text("source-secret", encoding="utf-8")
            workspace_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            pid = os.fork()
            if pid == 0:
                try:
                    os.fchdir(workspace_fd)
                    apply_workspace_landlock(workspace_fd)
                    code = (
                        "from pathlib import Path; "
                        "assert Path('marker').read_text() == 'workspace'; "
                        "tls = Path('/etc/ssl/openssl.cnf'); "
                        "assert not tls.exists() or tls.read_text(encoding='utf-8'); "
                        "Path('/dev/null').write_text('discarded'); "
                        "denied = False; "
                        "\\ntry: Path('/dev/zero').read_bytes()"
                        "\\nexcept PermissionError: denied = True"
                        "\\nassert denied, 'unapproved device remained accessible'; "
                        "Path('exec-created').write_text('ok')"
                    )
                    result = subprocess.run(
                        [str(Path(sys.executable).resolve()), "-c", code],
                        close_fds=True,
                        check=False,
                    )
                    os._exit(result.returncode)
                except BaseException:
                    os._exit(20)
            os.close(workspace_fd)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            self.assertEqual((workspace / "exec-created").read_text(encoding="utf-8"), "ok")

    def test_confined_exec_launcher_applies_policy_before_untrusted_command(self):
        with tempfile.TemporaryDirectory(prefix="nexbridge-workspace-launcher-") as root:
            base = Path(root)
            workspace = base / "workspace"
            source = base / "source"
            workspace.mkdir()
            source.mkdir()
            (workspace / "marker").write_text("workspace", encoding="utf-8")
            (source / "secret").write_text("source-secret", encoding="utf-8")
            workspace_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            code = (
                "from pathlib import Path; "
                "assert Path('marker').read_text(encoding='utf-8') == 'workspace'; "
                "Path('created').write_text('ok', encoding='utf-8'); "
                "p = Path(" + repr(str(source / "secret")) + "); "
                "denied = False; "
                "\ntry: p.read_text(encoding='utf-8')"
                "\nexcept PermissionError: denied = True"
                "\nassert denied, 'source project remained accessible'"
            )
            command = [
                str(Path(sys.executable).resolve()),
                "-m",
                "nexbridge_agent.workspace_exec",
                str(workspace_fd),
                "--",
                str(Path(sys.executable).resolve()),
                "-c",
                code,
            ]
            environment = dict(os.environ)
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            try:
                result = subprocess.run(
                    command,
                    cwd=base,
                    env=environment,
                    pass_fds=(workspace_fd,),
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            finally:
                os.close(workspace_fd)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((workspace / "created").read_text(encoding="utf-8"), "ok")

    def test_landlock_skips_absent_optional_runtime_path(self):
        if not hasattr(os, "fork"):
            self.skipTest("Requires fork")
        with tempfile.TemporaryDirectory(prefix="nexbridge-landlock-optional-") as root:
            workspace = Path(root) / "workspace"
            workspace.mkdir()
            (workspace / "marker").write_text("ok", encoding="utf-8")
            missing_runtime = Path(root) / "missing-runtime"
            workspace_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            pid = os.fork()
            if pid == 0:
                try:
                    os.fchdir(workspace_fd)
                    apply_workspace_landlock(
                        workspace_fd,
                        runtime_paths=("/usr", str(missing_runtime)),
                    )
                    if Path("marker").read_text(encoding="utf-8") != "ok":
                        os._exit(30)
                    os._exit(0)
                except BaseException:
                    os._exit(31)
            os.close(workspace_fd)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)

    def test_rejects_non_directory_descriptor(self):
        with tempfile.TemporaryFile() as file:
            with self.assertRaises(ValueError):
                apply_workspace_landlock(file.fileno())


if __name__ == "__main__":
    unittest.main()
