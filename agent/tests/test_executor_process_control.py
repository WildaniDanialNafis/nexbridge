import sys
import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import ApprovalRequest
from nexbridge_agent.executor_process_control import ExecutorProcessController
from nexbridge_agent.executor_processes import ExecutorProcessTable


class ExecutorProcessControllerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}")
        self.table = ExecutorProcessTable(max_active=2, max_runtime_seconds=10)
        self.controller = ExecutorProcessController(
            granted_root=self.root,
            process_table=self.table,
        )

    def tearDown(self):
        self.controller.shutdown()
        self.temp.cleanup()

    def approval(self, operation, argv, request_id="control-test-1"):
        return ApprovalRequest.create(
            request_id=request_id,
            project_path=self.project,
            granted_root=self.root,
            operation=operation,
            argv=argv,
            working_directory=self.project,
        )

    def test_start_requires_exact_consumed_approval_request(self):
        argv = [sys.executable, "-c", "print('controlled')"]
        with self.assertRaises(PermissionError):
            self.controller.start(project_path=str(self.project), argv=argv, request=None)
        result = self.controller.start(
            project_path=str(self.project),
            argv=argv,
            request=self.approval("package_script", argv),
        )
        self.assertEqual(result["project"], "demo")
        self.assertTrue(result["process_id"])

    def test_start_accepts_terminal_and_bash_approval_operations(self):
        argv = [sys.executable, "-c", "print('controlled process')"]
        for index, operation in enumerate(("command_console", "bash_script"), start=1):
            with self.subTest(operation=operation):
                result = self.controller.start(
                    project_path=str(self.project),
                    argv=argv,
                    request=self.approval(operation, argv, f"control-start-{index}"),
                )
                self.assertEqual(result["project"], "demo")
                self.assertTrue(result["process_id"])

    def test_start_rejects_non_process_operation_approval(self):
        argv = [sys.executable, "-c", "print('must not run')"]
        with self.assertRaises(PermissionError):
            self.controller.start(
                project_path=str(self.project),
                argv=argv,
                request=self.approval("git_push", argv, "control-git-push"),
            )

    def test_start_rejects_approval_for_different_argv(self):
        argv = [sys.executable, "-c", "print('actual')"]
        approval = self.approval(
            "package_script",
            [sys.executable, "-c", "print('different')"],
        )
        with self.assertRaises(PermissionError):
            self.controller.start(
                project_path=str(self.project),
                argv=argv,
                request=approval,
            )

    def test_read_and_stop_are_project_bound(self):
        argv = [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(10)"]
        started = self.controller.start(
            project_path=str(self.project),
            argv=argv,
            request=self.approval("package_script", argv),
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

        stop_argv = ["nexbridge-process-stop", started["process_id"]]
        stopped = self.controller.stop(
            project_path=str(self.project),
            process_id=started["process_id"],
            request=self.approval("stop_process", stop_argv, "control-stop-1"),
        )
        self.assertEqual(stopped["status"], "stopped")

    def test_stop_rejects_grant_for_another_process(self):
        argv = [sys.executable, "-c", "import time; time.sleep(10)"]
        started = self.controller.start(
            project_path=str(self.project),
            argv=argv,
            request=self.approval("package_script", argv),
        )
        other_id = "abcdefghijklmnopqrstuvwx"
        approval = self.approval(
            "stop_process",
            ["nexbridge-process-stop", other_id],
            "control-stop-mismatch",
        )
        with self.assertRaises(PermissionError):
            self.controller.stop(
                project_path=str(self.project),
                process_id=started["process_id"],
                request=approval,
            )


if __name__ == "__main__":
    unittest.main()
