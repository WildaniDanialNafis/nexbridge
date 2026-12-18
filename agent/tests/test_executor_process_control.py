import tempfile
import time
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority
from nexbridge_agent.executor_process_control import ExecutorProcessController
from nexbridge_agent.executor_processes import ExecutorProcessTable


class ExecutorProcessControllerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "package.json").write_text(
            '{"scripts":{"dev":"node server.js","build":"node build.js"}}'
        )
        self.source_secret = self.project / "source-secret.txt"
        self.source_secret.write_text("source must not be visible to the process", encoding="utf-8")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.npm = self.bin / "npm"
        self.npm.write_text(
            "#!/usr/bin/python3\n"
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "for escape in (os.setsid, lambda: os.setpgid(0, os.getpid())):\n"
            " child = os.fork()\n"
            " if child == 0:\n"
            "  try:\n"
            "   escape()\n"
            "  except PermissionError:\n"
            "   os._exit(42)\n"
            "  os._exit(43)\n"
            " _, status = os.waitpid(child, 0)\n"
            " if os.waitstatus_to_exitcode(status) != 42:\n"
            "  print('process-group-escape-allowed', flush=True)\n"
            "  raise SystemExit(1)\n"
            "print('process-group-escape-denied', flush=True)\n"
            "source = Path(" + repr(str(self.source_secret)) + ")\n"
            "try:\n"
            " source.read_text(encoding='utf-8')\n"
            " print('source-readable', flush=True)\n"
            "except PermissionError:\n"
            " print('source-denied', flush=True)\n"
            "snapshot = Path(os.environ['NEXBRIDGE_SNAPSHOT_PATH'])\n"
            "try:\n"
            " (snapshot / 'package.json').write_text('tampered', encoding='utf-8')\n"
            " print('snapshot-writable', flush=True)\n"
            "except PermissionError:\n"
            " print('snapshot-write-denied', flush=True)\n"
            "Path('workspace-output.txt').write_text('workspace-ok', encoding='utf-8')\n"
            "print('workspace-write-ok', flush=True)\n"
            "if len(sys.argv) > 2 and sys.argv[2] == 'dev': time.sleep(10)\n"
        )
        self.npm.chmod(0o755)
        self.argv = [str(self.npm), "run", "dev"]
        self.snapshot_store = self.root / "snapshots"
        self.workspace_store = self.root / "workspaces"
        self.snapshot_store.mkdir(mode=0o700)
        self.workspace_store.mkdir(mode=0o700)
        self.authority = HMACGrantAuthority(b"c" * 32, "process-control-test-instance")
        self.table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10)
        self.controller = ExecutorProcessController(
            granted_root=self.root,
            granted_projects={"demo"},
            authority=self.authority,
            snapshot_store=self.snapshot_store,
            workspace_store=self.workspace_store,
            process_table=self.table,
        )

    def tearDown(self):
        self.controller.shutdown()
        self.temp.cleanup()

    def approval(self, operation, argv, request_id="control-test-1"):
        request = ApprovalRequest.create(
            request_id=request_id,
            project_path=self.project,
            granted_root=self.root,
            operation=operation,
            argv=argv,
            working_directory=self.project,
        )
        return request, self.authority.issue(request)

    def test_start_requires_exact_signed_approval_request(self):
        with self.assertRaises(PermissionError):
            self.controller.start(
                project_path=str(self.project),
                argv=self.argv,
                request=None,
                grant=None,
            )
        request, grant = self.approval("package_script", self.argv)
        result = self.controller.start(
            project_path=str(self.project),
            argv=self.argv,
            request=request,
            grant=grant,
        )
        self.assertEqual(result["project"], "demo")
        self.assertEqual(result["script"], "dev")
        self.assertEqual(result["package_manager"], "npm")
        self.assertTrue(result["process_id"])
        self.assertRegex(result["snapshot_sha256"], r"^[0-9a-f]{64}$")
        deadline = time.monotonic() + 5
        lines = []
        while time.monotonic() < deadline:
            output = self.controller.read(
                project_path=str(self.project),
                process_id=result["process_id"],
            )
            lines = [item["line"] for item in output["lines"]]
            if "workspace-write-ok" in lines:
                break
            time.sleep(0.02)
        self.assertIn("source-denied", lines)
        self.assertIn("snapshot-write-denied", lines)
        self.assertIn("workspace-write-ok", lines)
        self.assertIn("process-group-escape-denied", lines)
        self.assertNotIn("process-group-escape-allowed", lines)
        snapshot_manifest = self.snapshot_store / result["snapshot_sha256"] / "package.json"
        self.assertEqual(
            snapshot_manifest.read_text(encoding="utf-8"),
            '{"scripts":{"dev":"node server.js","build":"node build.js"}}',
        )
        self.assertEqual(
            self.source_secret.read_text(encoding="utf-8"),
            "source must not be visible to the process",
        )

    def test_start_rejects_approval_for_different_argv(self):
        request, grant = self.approval(
            "package_script",
            [str(self.npm), "run", "build"],
        )
        with self.assertRaises(PermissionError):
            self.controller.start(
                project_path=str(self.project),
                argv=self.argv,
                request=request,
                grant=grant,
            )

    def test_start_rejects_non_package_manager_argv(self):
        argv = ["/usr/bin/python3", "-c", "print('not a package script')"]
        request, grant = self.approval("package_script", argv, "control-non-package")
        with self.assertRaises(ValueError):
            self.controller.start(
                project_path=str(self.project),
                argv=argv,
                request=request,
                grant=grant,
            )

    def test_read_and_stop_are_project_bound(self):
        request, grant = self.approval("package_script", self.argv)
        started = self.controller.start(
            project_path=str(self.project),
            argv=self.argv,
            request=request,
            grant=grant,
        )
        output = self.controller.read(
            project_path=str(self.project),
            process_id=started["process_id"],
        )
        self.assertEqual(output["process_id"], started["process_id"])

        other = self.root / "other"
        other.mkdir()
        (other / "package.json").write_text("{}")
        with self.assertRaises(PermissionError):
            self.controller.read(
                project_path=str(other),
                process_id=started["process_id"],
            )
        with self.assertRaises(PermissionError):
            self.controller.list(project_path=str(other))

        stop_argv = ["nexbridge-process-stop", started["process_id"]]
        stop_request, stop_grant = self.approval("stop_process", stop_argv, "control-stop-1")
        stopped = self.controller.stop(
            project_path=str(self.project),
            process_id=started["process_id"],
            request=stop_request,
            grant=stop_grant,
        )
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(list(self.workspace_store.iterdir()), [])

    def test_stop_rejects_grant_for_another_process(self):
        request, grant = self.approval("package_script", self.argv)
        started = self.controller.start(
            project_path=str(self.project),
            argv=self.argv,
            request=request,
            grant=grant,
        )
        other_id = "abcdefghijklmnopqrstuvwx"
        approval, stop_grant = self.approval(
            "stop_process",
            ["nexbridge-process-stop", other_id],
            "control-stop-mismatch",
        )
        with self.assertRaises(PermissionError):
            self.controller.stop(
                project_path=str(self.project),
                process_id=started["process_id"],
                request=approval,
                grant=stop_grant,
            )


if __name__ == "__main__":
    unittest.main()
