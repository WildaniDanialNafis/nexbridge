from __future__ import annotations

import os
import tempfile
import time
import unittest

from nexbridge_agent.workspace_process_identity import WorkspaceProcessIdentity
from nexbridge_agent.workspace_process_table import WorkspaceProcessTable


def identity(workspace_id: str = "workspace_123456789") -> WorkspaceProcessIdentity:
    return WorkspaceProcessIdentity(
        workspace_id=workspace_id,
        project_id="demo",
        snapshot_id="snapshot_123456789",
        snapshot_digest="a" * 64,
        source_generation="b" * 64,
    )


class WorkspaceProcessTableTests(unittest.TestCase):
    def test_start_read_and_list_are_bound_to_workspace_identity(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            table = WorkspaceProcessTable()
            try:
                result = table.start(
                    identity=identity(),
                    workspace_fd=fd,
                    argv=["/usr/bin/python3", "-c", "print('workspace-ok')"],
                    environment={"PATH": "/usr/bin", "PYTHONNOUSERSITE": "1", "PYTHONPATH": os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))},
                )
            finally:
                os.close(fd)
            process_id = result["process_id"]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                current = table.read(process_id=process_id, identity=identity())
                if current["status"] != "running":
                    break
                time.sleep(0.01)
            self.assertEqual(current["status"], "completed")
            self.assertEqual(current["lines"][0]["line"], "workspace-ok")
            self.assertEqual(len(table.list(identity=identity())), 1)
            with self.assertRaises(PermissionError):
                table.read(process_id=process_id, identity=identity("workspace_987654321"))
            table.shutdown()

    def test_process_table_has_no_project_path_or_cwd_arguments(self) -> None:
        self.assertNotIn("project_path", WorkspaceProcessTable.start.__annotations__)
        self.assertNotIn("cwd", WorkspaceProcessTable.start.__annotations__)


if __name__ == "__main__":
    unittest.main()
