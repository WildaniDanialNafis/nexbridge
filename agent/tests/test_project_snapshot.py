import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.project_snapshot import (
    ProjectSnapshotStore,
    SnapshotError,
    compute_project_snapshot_sha256,
)


class ProjectSnapshotDigestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "package.json").write_text('{"scripts":{"build":"node build.js"}}')
        (self.project / "src").mkdir()
        (self.project / "src" / "main.js").write_text("console.log('snapshot');\n")

    def tearDown(self):
        self.temp.cleanup()

    def test_digest_is_deterministic_and_binds_file_bytes_and_modes(self):
        first = compute_project_snapshot_sha256(self.project)
        second = compute_project_snapshot_sha256(self.project)
        self.assertEqual(first, second)
        (self.project / "src" / "main.js").write_text("console.log('changed');\n")
        self.assertNotEqual(first, compute_project_snapshot_sha256(self.project))

    def test_internal_relative_symlink_is_copied_without_following_it(self):
        (self.project / "src" / "entry.js").symlink_to("main.js")
        digest = compute_project_snapshot_sha256(self.project)
        store = ProjectSnapshotStore(
            snapshot_root=self.root / "snapshots",
            workspace_root=self.root / "workspaces",
        )
        prepared = store.prepare(project=self.project, expected_sha256=digest)
        try:
            self.assertTrue((prepared.workspace_path / "src" / "entry.js").is_symlink())
            self.assertEqual(
                (prepared.workspace_path / "src" / "entry.js").read_text(),
                "console.log('snapshot');\n",
            )
        finally:
            store.cleanup_workspace(prepared.workspace_id)

    def test_rejects_absolute_or_escaping_symlinks(self):
        outside = self.root / "outside.txt"
        outside.write_text("must-not-enter-snapshot")
        (self.project / "escape").symlink_to(outside)
        with self.assertRaises(SnapshotError):
            compute_project_snapshot_sha256(self.project)

    def test_rejects_special_files(self):
        fifo = self.project / "unsafe.fifo"
        os.mkfifo(fifo)
        with self.assertRaises(SnapshotError):
            compute_project_snapshot_sha256(self.project)

    def test_rejects_file_mutation_during_copy(self):
        store = ProjectSnapshotStore(
            snapshot_root=self.root / "snapshots",
            workspace_root=self.root / "workspaces",
        )
        approved = compute_project_snapshot_sha256(self.project)
        source_file = self.project / "src" / "main.js"
        from nexbridge_agent import project_snapshot

        original_write = project_snapshot._safe_write
        changed = False

        def mutate_after_copy(descriptor, data):
            nonlocal changed
            original_write(descriptor, data)
            if not changed:
                changed = True
                source_file.write_text("attacker-raced-the-copy")

        with patch("nexbridge_agent.project_snapshot._safe_write", side_effect=mutate_after_copy):
            with self.assertRaises(SnapshotError):
                store.prepare(project=self.project, expected_sha256=approved)

    def test_workspace_is_writable_and_source_is_never_modified(self):
        digest = compute_project_snapshot_sha256(self.project)
        store = ProjectSnapshotStore(
            snapshot_root=self.root / "snapshots",
            workspace_root=self.root / "workspaces",
        )
        prepared = store.prepare(project=self.project, expected_sha256=digest)
        try:
            target = prepared.workspace_path / "src" / "main.js"
            target.write_text("workspace-only")
            self.assertEqual((self.project / "src" / "main.js").read_text(), "console.log('snapshot');\n")
            self.assertEqual(target.read_text(), "workspace-only")
            self.assertEqual(prepared.snapshot_sha256, digest)
        finally:
            store.cleanup_workspace(prepared.workspace_id)

    def test_rejects_snapshot_digest_mismatch_without_publishing_workspace(self):
        store = ProjectSnapshotStore(
            snapshot_root=self.root / "snapshots",
            workspace_root=self.root / "workspaces",
        )
        with self.assertRaises(SnapshotError):
            store.prepare(project=self.project, expected_sha256="0" * 64)
        self.assertEqual(list(store.workspace_root.iterdir()), [])
        self.assertEqual(list(store.snapshot_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
