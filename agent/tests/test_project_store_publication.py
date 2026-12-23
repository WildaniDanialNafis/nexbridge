from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.project_store import ProjectStore, ProjectStoreError
from nexbridge_agent.project_store_protocol import authorize_project_store_peer


class ProjectStorePublicationTests(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("Project Store publication tests require a non-root service identity.")
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source_root = self.root / "projects"
        self.store_root = self.root / "store"
        self.source_root.mkdir(mode=0o700)
        self.source_root.chmod(0o2770)
        self.store_root.mkdir(mode=0o700)
        project = self.source_root / "demo"
        project.mkdir(mode=0o770)
        (project / "main.txt").write_text("before\n", encoding="utf-8")
        os.chmod(project / "main.txt", 0o660)
        self.store = self._new_store()
        self.snapshot = self.store.create_snapshot("demo")
        self.workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=self.snapshot.snapshot_id,
            digest=self.snapshot.digest,
            source_generation=self.snapshot.source_generation,
            executor_uid=os.getuid(),
        )
        self.workspace_fd = self._open_workspace()
        self._write_workspace("main.txt", "after\n")
        self.process_id = "0123456789abcdef0123456789abcdef"
        self.transaction_id = "abcdef0123456789abcdef0123456789"

    def tearDown(self):
        if getattr(self, "workspace_fd", -1) >= 0:
            os.close(self.workspace_fd)
        self.temporary.cleanup()

    def _new_store(self):
        return ProjectStore(
            source_root=self.source_root,
            store_root=self.store_root,
            workspace_gid=os.getegid(),
            project_write_gid=os.getegid(),
        )

    def _open_workspace(self):
        return self.store.open_bound_workspace_fd(
            workspace_id=self.workspace.workspace_id,
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            executor_uid=os.getuid(),
        )

    def _write_workspace(self, name: str, value: str):
        descriptor = os.open(name, os.O_WRONLY | os.O_TRUNC, dir_fd=self.workspace_fd)
        try:
            os.write(descriptor, value.encode("utf-8"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _close_workspace_fd(self):
        if self.workspace_fd >= 0:
            os.close(self.workspace_fd)
            self.workspace_fd = -1

    def _publish(self, *, status="completed", transaction_id=None):
        self._close_workspace_fd()
        return self.store.publish_workspace(
            workspace_id=self.workspace.workspace_id,
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            process_id=self.process_id,
            executor_uid=os.getuid(),
            execution_status=status,
            transaction_id=transaction_id or self.transaction_id,
        )

    def test_pub_001_only_executor_can_request_project_store_publication(self):
        """TEST-ID: PUB-001"""
        with self.assertRaises(PermissionError):
            authorize_project_store_peer(
                "publication.publish",
                2001,
                broker_uid=2001,
                executor_uid=2002,
            )
        authorize_project_store_peer(
            "publication.publish",
            2002,
            broker_uid=2001,
            executor_uid=2002,
        )

    def test_pub_002_publication_requires_terminal_execution_status(self):
        """TEST-ID: PUB-002"""
        with self.assertRaises(PermissionError):
            self._publish(status="running")
        self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())

    def test_pub_003_source_generation_is_checked_before_publication(self):
        """TEST-ID: PUB-003"""
        source_file = self.source_root / "demo" / "main.txt"
        source_file.write_text("external-change\n", encoding="utf-8")
        result = self._publish()
        self.assertEqual(result["publication_status"], "conflict")
        self.assertEqual(source_file.read_text(encoding="utf-8"), "external-change\n")

    def test_pub_004_aba_source_mutation_changes_generation_and_rejects_stale_workspace(self):
        """TEST-ID: PUB-004"""
        source_file = self.source_root / "demo" / "main.txt"
        original = source_file.read_bytes()
        original_stat = source_file.stat()
        source_file.write_bytes(b"temporary-change\n")
        source_file.write_bytes(original)
        os.utime(source_file, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        result = self._publish()
        self.assertEqual(result["publication_status"], "conflict")
        self.assertEqual(source_file.read_bytes(), original)

    def test_pub_005_conflict_does_not_partially_write_source_and_keeps_workspace(self):
        """TEST-ID: PUB-005"""
        source_file = self.source_root / "demo" / "main.txt"
        source_file.write_text("external-change\n", encoding="utf-8")
        result = self._publish()
        self.assertEqual(result["publication_status"], "conflict")
        self.assertEqual(source_file.read_text(encoding="utf-8"), "external-change\n")
        self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())
        descriptor = self._open_workspace()
        try:
            file_descriptor = os.open("main.txt", os.O_RDONLY, dir_fd=descriptor)
            try:
                self.assertEqual(os.read(file_descriptor, 100), b"after\n")
            finally:
                os.close(file_descriptor)
        finally:
            os.close(descriptor)

    def test_pub_006_interrupted_exchange_recovers_and_retries_idempotently(self):
        """TEST-ID: PUB-006"""
        original_exchange = self.store._exchange_project_directories

        def exchange_then_crash(*args, **kwargs):
            original_exchange(*args, **kwargs)
            raise RuntimeError("simulated process interruption after atomic exchange")

        self._close_workspace_fd()
        with patch.object(self.store, "_exchange_project_directories", side_effect=exchange_then_crash):
            with self.assertRaises(RuntimeError):
                self.store.publish_workspace(
                    workspace_id=self.workspace.workspace_id,
                    project_id=self.workspace.project_id,
                    snapshot_id=self.workspace.snapshot_id,
                    digest=self.workspace.digest,
                    source_generation=self.workspace.source_generation,
                    process_id=self.process_id,
                    executor_uid=os.getuid(),
                    execution_status="completed",
                    transaction_id=self.transaction_id,
                )
        recovered_store = self._new_store()
        status = recovered_store.publication_status(transaction_id=self.transaction_id)
        self.assertEqual(status["publication_status"], "committed")
        self.assertEqual((self.source_root / "demo" / "main.txt").read_text(encoding="utf-8"), "after\n")
        repeated = recovered_store.publish_workspace(
            workspace_id=self.workspace.workspace_id,
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            process_id=self.process_id,
            executor_uid=os.getuid(),
            execution_status="completed",
            transaction_id=self.transaction_id,
        )
        self.assertEqual(repeated["publication_status"], "committed")

    def test_pub_007_workspace_is_retained_after_conflict_for_owner_recovery(self):
        """TEST-ID: PUB-007"""
        (self.source_root / "demo" / "main.txt").write_text("owner-change\n", encoding="utf-8")
        result = self._publish()
        self.assertEqual(result["publication_status"], "conflict")
        self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())

    def test_pub_008_execution_and_publication_statuses_are_independently_reported(self):
        """TEST-ID: PUB-008"""
        result = self._publish(status="failed")
        self.assertEqual(result["execution_status"], "failed")
        self.assertEqual(result["publication_status"], "published")
        self.assertRegex(result["workspace_digest"], r"^[0-9a-f]{64}$")

    def test_pub_009_publication_rejects_unsafe_workspace_entries(self):
        """TEST-ID: PUB-009"""
        os.symlink("main.txt", "unsafe-link", dir_fd=self.workspace_fd)
        with self.assertRaises(ProjectStoreError):
            self._publish()
        self.assertEqual((self.source_root / "demo" / "main.txt").read_text(encoding="utf-8"), "before\n")
        self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())

    def test_pub_010_publication_preserves_workspace_file_mode_and_content_digest(self):
        """TEST-ID: PUB-010"""
        descriptor = os.open("main.txt", os.O_RDONLY, dir_fd=self.workspace_fd)
        try:
            os.fchmod(descriptor, 0o770)
        finally:
            os.close(descriptor)
        result = self._publish()
        published_file = self.source_root / "demo" / "main.txt"
        self.assertEqual(published_file.read_text(encoding="utf-8"), "after\n")
        self.assertEqual(published_file.stat().st_mode & 0o777, 0o770)
        self.assertEqual(result["publication_status"], "published")
        self.assertRegex(result["workspace_digest"], r"^[0-9a-f]{64}$")

    def test_rec_006_execution_crash_preserves_workspace_and_recovery_identity(self):
        """TEST-ID: REC-006"""
        self._close_workspace_fd()
        recovered_store = self._new_store()
        descriptor = recovered_store.open_bound_workspace_fd(
            workspace_id=self.workspace.workspace_id,
            project_id=self.workspace.project_id,
            snapshot_id=self.workspace.snapshot_id,
            digest=self.workspace.digest,
            source_generation=self.workspace.source_generation,
            executor_uid=os.getuid(),
        )
        try:
            file_descriptor = os.open("main.txt", os.O_RDONLY, dir_fd=descriptor)
            try:
                self.assertEqual(os.read(file_descriptor, 100), b"after\n")
            finally:
                os.close(file_descriptor)
        finally:
            os.close(descriptor)

    def test_rec_007_crash_during_publication_recovers_atomic_directory_state(self):
        """TEST-ID: REC-007"""
        original_exchange = self.store._exchange_project_directories

        def exchange_then_crash(*args, **kwargs):
            original_exchange(*args, **kwargs)
            raise RuntimeError("simulated crash at publication exchange boundary")

        self._close_workspace_fd()
        with patch.object(self.store, "_exchange_project_directories", side_effect=exchange_then_crash):
            with self.assertRaises(RuntimeError):
                self.store.publish_workspace(
                    workspace_id=self.workspace.workspace_id,
                    project_id=self.workspace.project_id,
                    snapshot_id=self.workspace.snapshot_id,
                    digest=self.workspace.digest,
                    source_generation=self.workspace.source_generation,
                    process_id=self.process_id,
                    executor_uid=os.getuid(),
                    execution_status="completed",
                    transaction_id=self.transaction_id,
                )
        recovered_store = self._new_store()
        self.assertEqual(
            recovered_store.publication_status(transaction_id=self.transaction_id)["publication_status"],
            "committed",
        )
        self.assertEqual((self.source_root / "demo" / "main.txt").read_text(encoding="utf-8"), "after\n")

    class SimulatedCrash(BaseException):
        pass

    def _crash_after_journal_state(self, target_state):
        self._close_workspace_fd()
        original_write = self.store._write_publication_journal

        def write_then_crash(transaction_id, record):
            original_write(transaction_id, record)
            if record.get("state") == target_state:
                raise self.SimulatedCrash(f"crash after {target_state} journal")

        with patch.object(self.store, "_write_publication_journal", side_effect=write_then_crash):
            with self.assertRaises(self.SimulatedCrash):
                self.store.publish_workspace(
                    workspace_id=self.workspace.workspace_id,
                    project_id=self.workspace.project_id,
                    snapshot_id=self.workspace.snapshot_id,
                    digest=self.workspace.digest,
                    source_generation=self.workspace.source_generation,
                    process_id=self.process_id,
                    executor_uid=os.getuid(),
                    execution_status="completed",
                    transaction_id=self.transaction_id,
                )
        recovered = self._new_store()
        return recovered

    def test_rec_013_crash_after_pending_marker_before_journal_fails_closed(self):
        self._close_workspace_fd()

        def crash_before_journal(_transaction_id, _record):
            raise self.SimulatedCrash("crash after marker, before journal")

        with patch.object(self.store, "_write_publication_journal", side_effect=crash_before_journal):
            with self.assertRaises(self.SimulatedCrash):
                self.store.publish_workspace(
                    workspace_id=self.workspace.workspace_id,
                    project_id=self.workspace.project_id,
                    snapshot_id=self.workspace.snapshot_id,
                    digest=self.workspace.digest,
                    source_generation=self.workspace.source_generation,
                    process_id=self.process_id,
                    executor_uid=os.getuid(),
                    execution_status="completed",
                    transaction_id=self.transaction_id,
                )

        marker = self.store.workspace_records_root / f"{self.workspace.workspace_id}.pending-transaction"
        with self.assertRaisesRegex(ProjectStoreError, "no matching durable journal"):
            self._new_store()
        self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())
        self.assertTrue(marker.is_file())

    def test_rec_014_crash_during_stage_copy_removes_only_partial_stage(self):
        self._close_workspace_fd()

        def crash_during_copy(_source_fd, destination_fd, _device, *, destination_gid=None):
            partial_fd = os.open(
                "partial-copy.txt",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=destination_fd,
            )
            try:
                os.write(partial_fd, b"partial")
                os.fsync(partial_fd)
            finally:
                os.close(partial_fd)
            raise self.SimulatedCrash("crash during stage copy")

        with patch.object(self.store, "_copy_tree", side_effect=crash_during_copy):
            with self.assertRaises(self.SimulatedCrash):
                self.store.publish_workspace(
                    workspace_id=self.workspace.workspace_id,
                    project_id=self.workspace.project_id,
                    snapshot_id=self.workspace.snapshot_id,
                    digest=self.workspace.digest,
                    source_generation=self.workspace.source_generation,
                    process_id=self.process_id,
                    executor_uid=os.getuid(),
                    execution_status="completed",
                    transaction_id=self.transaction_id,
                )

        stage = self.source_root / f".nexbridge-stage-{self.transaction_id}"
        recovered = self._new_store()
        journal = recovered._read_publication_journal(self.transaction_id)
        self.assertEqual(journal["state"], "failed")
        self.assertFalse(stage.exists())
        self.assertTrue((recovered.workspaces_root / self.workspace.workspace_id).is_dir())
        self.assertTrue((recovered.workspace_records_root / f"{self.workspace.workspace_id}.pending-transaction").is_file())

    def test_rec_015_crash_after_retaining_old_generation_completes_commit(self):
        self._close_workspace_fd()
        original_rename = os.rename
        stage_name = f".nexbridge-stage-{self.transaction_id}"
        retained_name = f"old-{self.transaction_id}"

        def rename_then_crash(source, destination, *args, **kwargs):
            original_rename(source, destination, *args, **kwargs)
            if source == stage_name and destination == retained_name:
                raise self.SimulatedCrash("crash after old generation was retained")

        with patch("nexbridge_agent.project_store.os.rename", side_effect=rename_then_crash):
            with self.assertRaises(self.SimulatedCrash):
                self.store.publish_workspace(
                    workspace_id=self.workspace.workspace_id,
                    project_id=self.workspace.project_id,
                    snapshot_id=self.workspace.snapshot_id,
                    digest=self.workspace.digest,
                    source_generation=self.workspace.source_generation,
                    process_id=self.process_id,
                    executor_uid=os.getuid(),
                    execution_status="completed",
                    transaction_id=self.transaction_id,
                )

        recovered = self._new_store()
        journal = recovered._read_publication_journal(self.transaction_id)
        self.assertEqual(journal["state"], "committed")
        self.assertTrue((self.source_root / ".nexbridge-retained" / retained_name).is_dir())
        self.assertEqual((self.source_root / "demo" / "main.txt").read_text(encoding="utf-8"), "after\n")
        self.assertTrue((recovered.workspaces_root / self.workspace.workspace_id).is_dir())

    def test_rec_016_invalid_journal_paths_fail_closed_without_filesystem_changes(self):
        """TEST-ID: REC-016"""
        source = self.source_root / "demo"
        original_source = (source / "main.txt").read_bytes()
        stage_name = f".nexbridge-stage-{self.transaction_id}"
        stage = self.source_root / stage_name
        stage.mkdir()
        (stage / "staged.txt").write_text("must remain", encoding="utf-8")
        stage_info = stage.stat()
        source_info = source.stat()
        base_record = {
            "transaction_id": self.transaction_id,
            "workspace_id": self.workspace.workspace_id,
            "project_id": "demo",
            "snapshot_id": self.snapshot.snapshot_id,
            "digest": self.snapshot.digest,
            "source_generation": self.snapshot.source_generation,
            "process_id": self.process_id,
            "executor_uid": os.getuid(),
            "execution_status": "completed",
            "state": "swapped",
            "stage_name": stage_name,
            "original_inode": [source_info.st_dev, source_info.st_ino],
            "created_at_ns": 1,
            "stage_inode": [stage_info.st_dev, stage_info.st_ino],
            "source_inode": [source_info.st_dev, source_info.st_ino],
            "retained_name": f"old-{self.transaction_id}",
        }
        mutations = (
            ("workspace traversal", {"workspace_id": "../outside"}),
            ("workspace absolute", {"workspace_id": "/tmp/outside"}),
            ("transaction mismatch", {"transaction_id": "../outside"}),
            ("empty transaction", {"transaction_id": ""}),
            ("retained traversal", {"retained_name": "../outside"}),
            ("retained absolute", {"retained_name": "/tmp/outside"}),
            ("retained empty", {"retained_name": ""}),
            ("retained mismatch", {"retained_name": "old-another-transaction"}),
            ("stage traversal", {"stage_name": "../outside"}),
            ("stage absolute", {"stage_name": "/tmp/outside"}),
            ("project traversal", {"project_id": "../outside"}),
            ("snapshot traversal", {"snapshot_id": "../outside"}),
        )
        journal_path = self.store.transactions_root / f"{self.transaction_id}.json"
        for label, mutation in mutations:
            with self.subTest(label=label):
                record = dict(base_record)
                record.update(mutation)
                journal_path.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
                journal_path.chmod(0o600)
                with self.assertRaises(ProjectStoreError):
                    self._new_store()
                self.assertEqual((source / "main.txt").read_bytes(), original_source)
                self.assertTrue(stage.is_dir())
                self.assertEqual((stage / "staged.txt").read_text(encoding="utf-8"), "must remain")
                self.assertFalse((self.source_root / ".nexbridge-retained" / f"old-{self.transaction_id}").exists())
                self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())
        journal_path.unlink()
        self.store._remove_staging(stage)

    def test_rec_009_crash_after_copying_journal_retains_opened_workspace(self):
        recovered = self._crash_after_journal_state("copying")
        record = recovered._read_publication_journal(self.transaction_id)
        self.assertEqual(record["state"], "failed")
        self.assertTrue(record["workspace_cleanup_pending"])
        self.assertTrue((recovered.workspaces_root / self.workspace.workspace_id).is_dir())
        self.assertTrue((recovered.workspace_records_root / f"{self.workspace.workspace_id}.pending-transaction").is_file())

    def test_rec_010_crash_after_prepared_journal_retains_workspace(self):
        recovered = self._crash_after_journal_state("prepared")
        record = recovered._read_publication_journal(self.transaction_id)
        self.assertEqual(record["state"], "failed")
        self.assertTrue((recovered.workspaces_root / self.workspace.workspace_id).is_dir())

    def test_rec_011_crash_after_swapped_journal_completes_commit(self):
        recovered = self._crash_after_journal_state("swapped")
        record = recovered._read_publication_journal(self.transaction_id)
        self.assertEqual(record["state"], "committed")
        self.assertTrue((recovered.workspaces_root / self.workspace.workspace_id).is_dir())
        self.assertFalse((recovered.workspace_records_root / f"{self.workspace.workspace_id}.pending-transaction").exists())

    def test_rec_012_crash_after_committed_journal_clears_marker_only(self):
        recovered = self._crash_after_journal_state("committed")
        record = recovered._read_publication_journal(self.transaction_id)
        self.assertEqual(record["state"], "committed")
        self.assertTrue((recovered.workspaces_root / self.workspace.workspace_id).is_dir())
        self.assertFalse((recovered.workspace_records_root / f"{self.workspace.workspace_id}.pending-transaction").exists())

    def test_rec_008_lost_publication_ack_does_not_publish_twice(self):
        """TEST-ID: REC-008"""
        original_status = self.store.publication_status
        self._close_workspace_fd()
        with patch.object(self.store, "publication_status", side_effect=RuntimeError("simulated lost acknowledgement")):
            with self.assertRaises(RuntimeError):
                self.store.publish_workspace(
                    workspace_id=self.workspace.workspace_id,
                    project_id=self.workspace.project_id,
                    snapshot_id=self.workspace.snapshot_id,
                    digest=self.workspace.digest,
                    source_generation=self.workspace.source_generation,
                    process_id=self.process_id,
                    executor_uid=os.getuid(),
                    execution_status="completed",
                    transaction_id=self.transaction_id,
                )
        status = self.store.publication_status(transaction_id=self.transaction_id)
        self.assertEqual(status["publication_status"], "committed")
        self.assertEqual((self.source_root / "demo" / "main.txt").read_text(encoding="utf-8"), "after\n")


if __name__ == "__main__":
    unittest.main()
