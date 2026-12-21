from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.service import (
    _create_project_store_ready_marker,
    _prepare_project_store_socket_parent,
    _remove_project_store_ready_marker,
)


class ProjectStoreReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.runtime = Path(self.temporary.name) / "runtime"
        self.runtime.mkdir(mode=0o700)

    def tearDown(self):
        self.temporary.cleanup()

    def test_socket_parent_is_service_owned_and_narrowly_traversable(self):
        _prepare_project_store_socket_parent(self.runtime, expected_gid=os.getegid())
        info = self.runtime.lstat()
        self.assertTrue(stat.S_ISDIR(info.st_mode))
        self.assertEqual(info.st_uid, os.geteuid())
        self.assertEqual(info.st_gid, os.getegid())
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o710)

    def test_readiness_marker_is_exclusive_private_and_removed_by_identity(self):
        marker = self.runtime / "project-store-ready"
        identity = _create_project_store_ready_marker(marker)
        info = marker.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(info.st_uid, os.geteuid())
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o444)
        self.assertIn("pid=", marker.read_text(encoding="ascii"))
        with self.assertRaises(FileExistsError):
            _create_project_store_ready_marker(marker)
        _remove_project_store_ready_marker(marker, identity)
        self.assertFalse(marker.exists())

    def test_readiness_cleanup_does_not_remove_replaced_marker(self):
        marker = self.runtime / "project-store-ready"
        identity = _create_project_store_ready_marker(marker)
        marker.rename(self.runtime / "original-marker")
        marker.write_text("replacement", encoding="ascii")
        _remove_project_store_ready_marker(marker, identity)
        self.assertEqual(marker.read_text(encoding="ascii"), "replacement")


if __name__ == "__main__":
    unittest.main()
