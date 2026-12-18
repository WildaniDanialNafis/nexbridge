from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.project_snapshot import (
    SnapshotLimits,
    compute_project_digest,
    copy_project_snapshot,
)


class ProjectSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.store = self.root / "snapshots"
        self.store.mkdir(mode=0o700)
        self.store.chmod(0o700)

    def tearDown(self):
        self.temporary.cleanup()

    def test_digest_is_deterministic_across_creation_order(self):
        first = self.root / "first"
        second = self.root / "second"
        first.mkdir()
        second.mkdir()
        (first / "z.txt").write_text("z", encoding="utf-8")
        (first / "a.txt").write_text("a", encoding="utf-8")
        (second / "a.txt").write_text("a", encoding="utf-8")
        (second / "z.txt").write_text("z", encoding="utf-8")
        first.chmod(0o750)
        second.chmod(0o750)
        (first / "a.txt").chmod(0o640)
        (first / "z.txt").chmod(0o644)
        (second / "a.txt").chmod(0o640)
        (second / "z.txt").chmod(0o644)

        self.assertEqual(
            compute_project_digest(first).sha256,
            compute_project_digest(second).sha256,
        )

    def test_snapshot_copies_exact_bytes_and_is_content_addressed(self):
        (self.project / "src").mkdir()
        (self.project / "src" / "main.js").write_text("console.log('ok')\n", encoding="utf-8")
        (self.project / "package.json").write_text('{"scripts":{"build":"node src/main.js"}}', encoding="utf-8")
        (self.project / "package.json").chmod(0o640)
        approved = compute_project_digest(self.project)

        result = copy_project_snapshot(
            self.project,
            self.store,
            expected_sha256=approved.sha256,
        )

        self.assertEqual(result.sha256, approved.sha256)
        self.assertEqual(result.path, self.store / approved.sha256)
        self.assertEqual((result.path / "src" / "main.js").read_text(encoding="utf-8"), "console.log('ok')\n")
        self.assertEqual(compute_project_digest(result.path).sha256, approved.sha256)
        self.assertEqual(result.total_bytes, approved.total_bytes)

        reused = copy_project_snapshot(self.project, self.store, expected_sha256=approved.sha256)
        self.assertEqual(reused.path, result.path)
        self.assertEqual(reused.sha256, result.sha256)

    def test_digest_mismatch_discards_temporary_snapshot(self):
        (self.project / "file.txt").write_text("approved content", encoding="utf-8")
        with self.assertRaises(PermissionError):
            copy_project_snapshot(self.project, self.store, expected_sha256="0" * 64)
        self.assertEqual(list(self.store.iterdir()), [])

    def test_source_symlinks_are_rejected(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        (self.project / "escape").symlink_to(outside)
        with self.assertRaises(PermissionError):
            compute_project_digest(self.project)
        with self.assertRaises(PermissionError):
            copy_project_snapshot(self.project, self.store)
        self.assertEqual(list(self.store.iterdir()), [])

    def test_special_files_are_rejected(self):
        fifo = self.project / "named-pipe"
        os.mkfifo(fifo)
        with self.assertRaises(PermissionError):
            compute_project_digest(self.project)

    def test_hardlinks_are_copied_as_independent_regular_files(self):
        original = self.project / "a.txt"
        original.write_text("shared inode", encoding="utf-8")
        os.link(original, self.project / "b.txt")
        result = copy_project_snapshot(self.project, self.store)
        copied_a = result.path / "a.txt"
        copied_b = result.path / "b.txt"
        self.assertEqual(copied_a.read_text(encoding="utf-8"), "shared inode")
        self.assertEqual(copied_b.read_text(encoding="utf-8"), "shared inode")
        self.assertNotEqual(copied_a.stat().st_ino, copied_b.stat().st_ino)
        self.assertNotEqual(copied_a.stat().st_ino, original.stat().st_ino)

    def test_existing_snapshot_with_external_hardlink_alias_is_rejected(self):
        (self.project / "file.txt").write_text("content", encoding="utf-8")
        result = copy_project_snapshot(self.project, self.store)
        outside_alias = self.root / "outside-alias"
        os.link(result.path / "file.txt", outside_alias)
        with self.assertRaises(PermissionError):
            copy_project_snapshot(self.project, self.store)

    def test_file_mutation_during_read_fails_closed(self):
        target = self.project / "large.bin"
        target.write_bytes(b"a" * (2 * 1024 * 1024))
        real_read = os.read
        mutated = False

        def mutate_after_first_read(descriptor, length):
            nonlocal mutated
            chunk = real_read(descriptor, length)
            if chunk and not mutated:
                mutated = True
                target.write_bytes(b"b" * (2 * 1024 * 1024))
            return chunk

        with patch("nexbridge_agent.project_snapshot.os.read", side_effect=mutate_after_first_read):
            with self.assertRaises(PermissionError):
                copy_project_snapshot(self.project, self.store)
        self.assertEqual(list(self.store.iterdir()), [])

    def test_directory_entry_added_during_scan_fails_closed(self):
        (self.project / "existing.txt").write_text("existing", encoding="utf-8")
        real_listdir = os.listdir
        calls = 0

        def add_entry_after_initial_listing(descriptor):
            nonlocal calls
            names = real_listdir(descriptor)
            calls += 1
            if calls == 1:
                (self.project / "late.txt").write_text("late", encoding="utf-8")
            return names

        with patch("nexbridge_agent.project_snapshot.os.listdir", side_effect=add_entry_after_initial_listing):
            with self.assertRaises(PermissionError):
                compute_project_digest(self.project)

    def test_file_and_total_size_limits_are_enforced(self):
        (self.project / "large.txt").write_text("12345", encoding="utf-8")
        with self.assertRaises(ValueError):
            compute_project_digest(self.project, limits=SnapshotLimits(max_file_bytes=4, max_total_bytes=8))
        with self.assertRaises(ValueError):
            compute_project_digest(self.project, limits=SnapshotLimits(max_file_bytes=8, max_total_bytes=4))

    def test_entry_count_depth_and_path_limits_are_enforced(self):
        (self.project / "nested").mkdir()
        (self.project / "nested" / "file.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            compute_project_digest(self.project, limits=SnapshotLimits(max_entries=1))
        with self.assertRaises(ValueError):
            compute_project_digest(self.project, limits=SnapshotLimits(max_depth=0))
        with self.assertRaises(ValueError):
            compute_project_digest(self.project, limits=SnapshotLimits(max_path_bytes=3))

    def test_snapshot_store_must_be_private_and_owned_by_executor(self):
        self.store.chmod(0o750)
        with self.assertRaises(PermissionError):
            copy_project_snapshot(self.project, self.store)
        self.store.chmod(0o700)

    def test_source_root_must_be_absolute_non_root_and_no_symlink_components(self):
        with self.assertRaises(ValueError):
            compute_project_digest(Path("."))
        with self.assertRaises(ValueError):
            compute_project_digest(Path("/"))
        alias = self.root / "project-alias"
        alias.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(OSError):
            compute_project_digest(alias)


if __name__ == "__main__":
    unittest.main()
