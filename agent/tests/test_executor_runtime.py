import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from nexbridge_agent.approval_protocol import HMACGrantAuthority
from nexbridge_agent.executor_runtime import create_executor_runtime


class ExecutorRuntimeCompositionTest(unittest.TestCase):
    def test_composes_one_verified_sandbox_for_one_shot_and_lifecycle_execution(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "demo"
            project.mkdir()
            cache = root / "cache"
            history_dir = root / "executor-state"
            history_dir.mkdir(mode=0o700)
            socket_dir = root / "executor-socket"
            socket_dir.mkdir(mode=0o750)
            sandbox = MagicMock()
            sandbox.side_effect = lambda argv, _project, _environment: argv

            with patch("nexbridge_agent.executor_runtime.SystemManagerExecutorSandbox", return_value=sandbox) as factory:
                runtime = create_executor_runtime(
                    granted_root=root,
                    granted_projects={"demo"},
                    broker_uid=__import__("os").getuid(),
                    authority=HMACGrantAuthority(b"r" * 32, "runtime-composition-test"),
                    cache_root=cache,
                    inaccessible_paths=[root / "approval-key"],
                    process_history_path=history_dir / "process-history.sqlite3",
                    socket_path=socket_dir / "executor.sock",
                    broker_gid=__import__("os").getgid(),
                )
            try:
                factory.assert_called_once()
                sandbox.verify.assert_called_once_with(project)
                self.assertIs(runtime.process_table.command_builder, sandbox)
                self.assertIs(runtime.request_handler.command_builder, sandbox)
                self.assertIs(runtime.process_controller.process_table, runtime.process_table)
                self.assertIs(runtime.request_handler.process_controller, runtime.process_controller)
                self.assertIs(runtime.unix_server.handler, runtime.request_handler)
            finally:
                runtime.shutdown()


if __name__ == "__main__":
    unittest.main()
