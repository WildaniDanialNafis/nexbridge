from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.landlock import (
    LandlockUnavailable,
    _FS_IOCTL_DEV,
    _FS_REFER,
    _FS_RESOLVE_UNIX,
    _FS_TRUNCATE,
    _handled_filesystem_rights,
    apply_landlock,
    apply_process_group_seccomp,
    query_landlock_abi,
)


class LandlockPolicyTests(unittest.TestCase):
    def test_abi_three_handles_refer_and_truncate(self):
        rights = _handled_filesystem_rights(3)
        self.assertTrue(rights & _FS_REFER)
        self.assertTrue(rights & _FS_TRUNCATE)
        self.assertFalse(rights & _FS_IOCTL_DEV)
        self.assertFalse(rights & _FS_RESOLVE_UNIX)

    def test_abi_five_handles_device_ioctl_without_granting_it(self):
        rights = _handled_filesystem_rights(5)
        self.assertTrue(rights & _FS_IOCTL_DEV)
        self.assertFalse(_handled_filesystem_rights(5) & _FS_RESOLVE_UNIX)

    def test_abi_nine_handles_external_unix_socket_resolution(self):
        self.assertTrue(_handled_filesystem_rights(9) & _FS_RESOLVE_UNIX)

    def test_unreviewed_abi_versions_fail_closed(self):
        for version in (0, 1, 2, 12, 99):
            with self.subTest(version=version), self.assertRaises(LandlockUnavailable):
                _handled_filesystem_rights(version)

    def test_unknown_architecture_fails_closed(self):
        with patch("nexbridge_agent.landlock.platform.machine", return_value="unknown-cpu"):
            with self.assertRaises(LandlockUnavailable):
                query_landlock_abi()

    def test_apply_rejects_abi_below_three(self):
        with patch("nexbridge_agent.landlock._require_single_threaded_process"), patch(
            "nexbridge_agent.landlock.query_landlock_abi", return_value=2
        ):
            with self.assertRaises(LandlockUnavailable):
                apply_landlock(
                    snapshot_path=Path("/unused/snapshot"),
                    workspace_path=Path("/unused/workspace"),
                    runtime_paths=[Path("/usr")],
                )

    def test_runtime_allowlist_must_not_overlap_snapshot_or_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = root / "snapshot"
            workspace = root / "workspace"
            runtime = root / "runtime"
            snapshot.mkdir()
            workspace.mkdir()
            runtime.mkdir()
            script = f"""
from pathlib import Path
from unittest.mock import patch
from nexbridge_agent.landlock import apply_landlock
with patch("nexbridge_agent.landlock.query_landlock_abi", return_value=3):
    apply_landlock(snapshot_path=Path({str(snapshot)!r}),
                   workspace_path=Path({str(workspace)!r}),
                   runtime_paths=[Path({str(root)!r})])
"""
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("overlap", result.stderr)

    def test_runtime_allowlist_rejects_file_entries(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = root / "snapshot"
            workspace = root / "workspace"
            runtime_file = root / "runtime.txt"
            snapshot.mkdir()
            workspace.mkdir()
            runtime_file.write_text("runtime", encoding="utf-8")
            script = f"""
from pathlib import Path
from unittest.mock import patch
from nexbridge_agent.landlock import apply_landlock
with patch("nexbridge_agent.landlock.query_landlock_abi", return_value=3):
    apply_landlock(snapshot_path=Path({str(snapshot)!r}),
                   workspace_path=Path({str(workspace)!r}),
                   runtime_paths=[Path({str(runtime_file)!r})])
"""
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("directories", result.stderr)


class ProcessGroupSeccompTests(unittest.TestCase):
    def test_descendants_cannot_change_session_or_process_group(self):
        script = """
import os
from nexbridge_agent.landlock import apply_process_group_seccomp
apply_process_group_seccomp()
for operation in (os.setsid, lambda: os.setpgid(0, 0)):
    try:
        operation()
    except PermissionError:
        continue
    raise AssertionError("process-group escape syscall was not blocked")
print("process-group restrictions active")
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("process-group restrictions active", result.stdout)


class LandlockIntegrationTests(unittest.TestCase):
    def test_exact_runtime_file_allowlist_does_not_expose_sibling_files(self):
        try:
            abi = query_landlock_abi()
        except (LandlockUnavailable, OSError) as exc:
            self.skipTest(str(exc))
        if abi < 3 or abi > 11:
            self.skipTest(f"Landlock ABI {abi} is outside the tested integration range.")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = root / "snapshot"
            workspace = root / "workspace"
            runtime_dir = root / "runtime"
            for directory in (snapshot, workspace, runtime_dir):
                directory.mkdir()
            allowed_file = runtime_dir / "allowed.conf"
            denied_file = runtime_dir / "secret.conf"
            allowed_file.write_text("runtime config", encoding="utf-8")
            denied_file.write_text("not allowlisted", encoding="utf-8")
            script = f"""
from pathlib import Path
from nexbridge_agent.landlock import apply_landlock
apply_landlock(
    snapshot_path=Path({str(snapshot)!r}),
    workspace_path=Path({str(workspace)!r}),
    runtime_paths=[Path({str(Path(sys.prefix).resolve())!r})],
    runtime_files=[Path({str(allowed_file)!r})],
)
assert Path({str(allowed_file)!r}).read_text(encoding="utf-8") == "runtime config"
try:
    Path({str(denied_file)!r}).read_text(encoding="utf-8")
except PermissionError:
    pass
else:
    raise AssertionError("non-allowlisted sibling runtime file was readable")
"""
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)


    def test_snapshot_is_read_only_workspace_is_writable_and_siblings_are_denied(self):
        try:
            abi = query_landlock_abi()
        except (LandlockUnavailable, OSError) as exc:
            self.skipTest(str(exc))
        if abi < 3 or abi > 11:
            self.skipTest(f"Landlock ABI {abi} is outside the tested integration range.")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = root / "snapshot"
            workspace = root / "workspace"
            source = root / "source-project"
            sibling = root / "sibling-project"
            for directory in (snapshot, workspace, source, sibling):
                directory.mkdir()
            (snapshot / "approved.txt").write_text("approved snapshot", encoding="utf-8")
            (snapshot / "read-only.txt").write_text("immutable bytes", encoding="utf-8")
            (source / "source-secret.txt").write_text("source secret", encoding="utf-8")
            (sibling / "sibling-secret.txt").write_text("sibling secret", encoding="utf-8")

            runtime = {
                Path("/usr"),
                Path("/lib"),
                Path("/lib64"),
                Path(sys.prefix),
                Path(sys.base_prefix),
                Path(sys.executable).resolve().parent,
                Path("/etc/ssl/certs"),
            }
            runtime = {path for path in runtime if path.exists()}
            script = f"""
import os
import subprocess
import sys
from pathlib import Path
from nexbridge_agent.landlock import apply_landlock

snapshot = Path({str(snapshot)!r})
workspace = Path({str(workspace)!r})
source_file = Path({str(source / "source-secret.txt")!r})
sibling_file = Path({str(sibling / "sibling-secret.txt")!r})
runtime = [Path(value) for value in {sorted(str(path) for path in runtime)!r}]
apply_landlock(
    snapshot_path=snapshot,
    workspace_path=workspace,
    runtime_paths=runtime,
    runtime_executables=[Path(python_executable := __import__('sys').executable).resolve()],
)

assert (snapshot / "approved.txt").read_text(encoding="utf-8") == "approved snapshot"
(workspace / "created.txt").write_text("workspace output", encoding="utf-8")

for denied in (source_file, sibling_file):
    try:
        denied.open("rb").read()
    except PermissionError:
        pass
    else:
        raise AssertionError(f"unexpected read access: {{denied}}")
    try:
        denied.open("wb").write(b"changed")
    except PermissionError:
        pass
    else:
        raise AssertionError(f"unexpected write access: {{denied}}")

# Landlock does not mediate chmod; content writes must remain denied anyway.
os.chmod(snapshot / "read-only.txt", 0o600)
try:
    (snapshot / "read-only.txt").write_text("changed", encoding="utf-8")
except PermissionError:
    pass
else:
    raise AssertionError("snapshot write was not denied")

python_executable = str(Path(sys.executable).resolve())
child_code = (
    "import os,sys\\n"
    "try:\\n"
    " os.open(sys.argv[1], os.O_RDONLY)\\n"
    "except PermissionError:\\n"
    " raise SystemExit(0)\\n"
    "raise SystemExit(9)\\n"
)
child = subprocess.run(
    [python_executable, "-S", "-c", child_code, str(sibling_file)],
    capture_output=True,
    text=True,
    timeout=10,
)
if child.returncode != 0:
    raise AssertionError(
        f"Landlock child check failed (rc={{child.returncode}}): {{child.stderr}}"
    )
"""
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertEqual((workspace / "created.txt").read_text(encoding="utf-8"), "workspace output")
            self.assertEqual((snapshot / "read-only.txt").read_text(encoding="utf-8"), "immutable bytes")


if __name__ == "__main__":
    unittest.main()
