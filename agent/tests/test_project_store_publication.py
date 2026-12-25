from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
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
        result = self._publish(status="completed")
        self.assertEqual(result["execution_status"], "completed")
        self.assertEqual(result["publication_status"], "published")
        self.assertRegex(result["workspace_digest"], r"^[0-9a-f]{64}$")

    def test_failed_and_stopped_execution_cannot_publish(self):
        for status in ("failed", "stopped"):
            with self.subTest(status=status):
                with self.assertRaisesRegex(PermissionError, "successfully completed"):
                    self._publish(status=status)
                self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())

    def test_concurrent_publication_is_idempotent_for_one_workspace_process(self):
        self._close_workspace_fd()
        barrier = threading.Barrier(4)

        def publish(_index):
            barrier.wait(timeout=5)
            return self.store.publish_workspace(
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

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(publish, range(4)))
        self.assertTrue(all(item["publication_status"] in {"published", "committed"} for item in results))
        self.assertEqual(len(list(self.store.transactions_root.glob("*.json"))), 1)
        self.assertEqual((self.source_root / "demo" / "main.txt").read_text(encoding="utf-8"), "after\n")
        self.assertTrue((self.store.workspaces_root / self.workspace.workspace_id).is_dir())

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

    def test_rec_025_recovery_rejects_replaced_swapped_stage_generation(self):
        """TEST-ID: REC-025"""
        self._close_workspace_fd()

        stage_name = f".nexbridge-stage-{self.transaction_id}"
        stage_path = self.source_root / stage_name
        preserved_path = self.root / "preserved-original-stage"
        retained_path = (
            self.source_root
            / ".nexbridge-retained"
            / f"old-{self.transaction_id}"
        )

        with patch.object(
            self.store,
            "_ensure_retained_root",
            side_effect=self.SimulatedCrash(
                "simulated crash after swapped journal, before retaining"
            ),
        ):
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

        journal = self.store._read_publication_journal(self.transaction_id)
        self.assertEqual(journal["state"], "swapped")
        self.assertTrue(stage_path.is_dir())

        os.rename(stage_path, preserved_path)
        stage_path.mkdir(mode=0o700)
        (stage_path / "replacement.txt").write_text(
            "must remain untouched",
            encoding="utf-8",
        )

        with self.assertRaises(ProjectStoreError):
            self._new_store()

        self.assertEqual(
            (preserved_path / "main.txt").read_text(encoding="utf-8"),
            "before\n",
        )
        self.assertEqual(
            (stage_path / "replacement.txt").read_text(encoding="utf-8"),
            "must remain untouched",
        )
        self.assertFalse(retained_path.exists())

        journal = self.store._read_publication_journal(self.transaction_id)
        self.assertEqual(journal["state"], "swapped")

    def test_rec_019_recovery_rejects_symlink_retained_generation(self):
        """TEST-ID: REC-019"""
        self._close_workspace_fd()

        original_rename = os.rename
        stage_name = f".nexbridge-stage-{self.transaction_id}"
        retained_name = f"old-{self.transaction_id}"
        retained_root = self.source_root / ".nexbridge-retained"
        retained_path = retained_root / retained_name
        preserved_path = self.root / "preserved-old-generation"

        def rename_then_replace_with_symlink(source, destination, *args, **kwargs):
            original_rename(source, destination, *args, **kwargs)
            if source == stage_name and destination == retained_name:
                original_rename(retained_path, preserved_path)
                os.symlink(preserved_path, retained_path)
                raise self.SimulatedCrash(
                    "simulated crash after retained generation was replaced by symlink"
                )

        with patch(
            "nexbridge_agent.project_store.os.rename",
            side_effect=rename_then_replace_with_symlink,
        ):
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

        self.assertTrue(retained_path.is_symlink())
        self.assertEqual(
            (preserved_path / "main.txt").read_text(encoding="utf-8"),
            "before\n",
        )

        with self.assertRaises(Exception) as raised:
            self._new_store()

        self.assertEqual(type(raised.exception).__name__, "ProjectStoreError")
        self.assertTrue(retained_path.is_symlink())
        self.assertEqual(
            (preserved_path / "main.txt").read_text(encoding="utf-8"),
            "before\n",
        )

        journal = self.store._read_publication_journal(self.transaction_id)
        self.assertEqual(journal["state"], "swapped")

        marker = (
            self.store.workspace_records_root
            / f"{self.workspace.workspace_id}.pending-transaction"
        )
        self.assertTrue(marker.is_file())

    def test_rec_018_recursive_cleanup_does_not_delete_renamed_child(self):
        """TEST-ID: REC-018"""
        candidate = self.store.staging_root / "snapshot-race-test"
        child = candidate / "child"
        outside = self.root / "outside"
        candidate.mkdir(mode=0o700)
        child.mkdir(mode=0o770)
        outside.mkdir(mode=0o700)
        payload = child / "important.txt"
        payload.write_text("preserve me\\n", encoding="utf-8")

        child_info = child.stat()
        original_remove_tree_contents = self.store._remove_tree_contents
        moved = False

        def move_open_child(directory_fd, device, mount_id, expected_parent):
            nonlocal moved
            opened = os.fstat(directory_fd)
            if (opened.st_dev, opened.st_ino) == (child_info.st_dev, child_info.st_ino):
                os.rename(child, outside / "moved-child")
                moved = True
            return original_remove_tree_contents(
                directory_fd,
                device,
                mount_id,
                expected_parent,
            )

        with patch.object(
            self.store,
            "_remove_tree_contents",
            side_effect=move_open_child,
        ):
            with self.assertRaisesRegex(
                ProjectStoreError,
                "moved outside its expected parent",
            ):
                self.store._remove_staging(candidate)

        self.assertTrue(moved, "test did not move the child after its FD was opened")
        preserved = outside / "moved-child" / "important.txt"
        self.assertTrue(
            preserved.is_file(),
            "recursive cleanup deleted content after the child directory was moved outside the candidate",
        )
        self.assertEqual(preserved.read_text(encoding="utf-8"), "preserve me\\n")

    def test_rec_017_open_and_release_are_serialized(self):
        """TEST-ID: REC-017"""
        self._close_workspace_fd()

        record_path = self.store.workspace_records_root / f"{self.workspace.workspace_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["state"] = "created"
        record_path.chmod(0o600)
        record_path.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        record_path.chmod(0o400)

        open_reached_replace = threading.Event()
        allow_open_replace = threading.Event()
        release_started = threading.Event()
        release_finished = threading.Event()
        open_result = []
        open_errors = []
        release_result = []
        release_errors = []

        original_replace = os.replace

        def gated_replace(source, destination, *args, **kwargs):
            if Path(destination) == record_path and not open_reached_replace.is_set():
                open_reached_replace.set()
                if not allow_open_replace.wait(timeout=10):
                    raise TimeoutError("test barrier was not released")
            return original_replace(source, destination, *args, **kwargs)

        def open_workspace():
            try:
                open_result.append(self._open_workspace())
            except BaseException as exc:
                open_errors.append(exc)

        def release_workspace():
            release_started.set()
            try:
                release_result.append(
                    self.store.release_bound_workspace(
                        workspace_id=self.workspace.workspace_id,
                        executor_uid=os.getuid(),
                    )
                )
            except BaseException as exc:
                release_errors.append(exc)
            finally:
                release_finished.set()

        opener = threading.Thread(target=open_workspace, daemon=True)
        releaser = threading.Thread(target=release_workspace, daemon=True)

        try:
            with patch("nexbridge_agent.project_store.os.replace", side_effect=gated_replace):
                opener.start()
                self.assertTrue(
                    open_reached_replace.wait(timeout=5),
                    "open did not reach the ownership-record replacement barrier",
                )

                # Release runs concurrently while open is paused after FD acquisition.
                releaser.start()
                self.assertTrue(
                    release_started.wait(timeout=5),
                    "release thread did not start",
                )

                # A correct lifecycle lock keeps release from completing until
                # open commits its state transition and releases that lock.
                premature_release = release_finished.wait(timeout=0.25)

                # Always unblock open before making assertions or leaving the test.
                allow_open_replace.set()
                opener.join(timeout=10)
                releaser.join(timeout=10)

            self.assertFalse(opener.is_alive(), "open thread did not finish")
            self.assertFalse(releaser.is_alive(), "release thread did not finish")
            self.assertFalse(open_errors, f"open failed unexpectedly: {open_errors!r}")
            self.assertFalse(release_errors, f"release failed unexpectedly: {release_errors!r}")
            self.assertEqual(len(open_result), 1)
            self.assertEqual(len(release_result), 1)
            self.assertFalse(
                premature_release,
                "release completed while open was paused between FD acquisition and state commit",
            )
            self.assertFalse(
                release_result[0],
                "release should refuse to remove a workspace after it is opened",
            )
            self.assertTrue(
                (self.store.workspaces_root / self.workspace.workspace_id).is_dir(),
                "workspace disappeared while open was completing",
            )
        finally:
            allow_open_replace.set()
            opener.join(timeout=10)
            releaser.join(timeout=10)
            for descriptor in open_result:
                os.close(descriptor)


    def test_rec_024a_startup_recovery_reads_pinned_pending_marker(self):
        """TEST-ID: REC-024A"""
        workspace_id = self.workspace.workspace_id
        marker_path = self.store.workspace_records_root / f"{workspace_id}.pending-transaction"
        pinned_path = self.root / "pending-marker-original"
        replacement_path = self.root / "pending-marker-replacement"
        journal_path = self.store.transactions_root / f"{self.transaction_id}.json"

        journal = {
            "transaction_id": self.transaction_id,
            "workspace_id": workspace_id,
            "project_id": self.workspace.project_id,
            "snapshot_id": self.workspace.snapshot_id,
            "digest": self.workspace.digest,
            "source_generation": self.workspace.source_generation,
            "process_id": self.process_id,
            "executor_uid": os.getuid(),
            "execution_status": "completed",
            "state": "failed",
        }
        self.store._write_publication_journal(self.transaction_id, journal)

        original_payload = self.transaction_id.encode("ascii")
        replacement_transaction_id = "fedcba9876543210fedcba9876543210"
        marker_path.write_bytes(original_payload)
        marker_path.chmod(0o600)
        replacement_path.write_text(replacement_transaction_id, encoding="ascii")
        replacement_path.chmod(0o600)

        original_open = os.open
        replacement_done = False

        def gated_open(path_arg, flags, *args, **kwargs):
            nonlocal replacement_done
            descriptor = original_open(path_arg, flags, *args, **kwargs)
            if (
                Path(path_arg) == marker_path
                and (flags & os.O_ACCMODE) == os.O_RDONLY
                and not replacement_done
            ):
                os.replace(marker_path, pinned_path)
                os.symlink(replacement_path, marker_path)
                replacement_done = True
            return descriptor

        try:
            with patch("nexbridge_agent.project_store.os.open", side_effect=gated_open):
                self.store._recover_orphaned_workspaces()

            self.assertTrue(replacement_done, "startup did not open the pending marker")
            self.assertTrue(marker_path.is_symlink())
            self.assertEqual(pinned_path.read_bytes(), original_payload)
            self.assertTrue(
                (self.store.workspaces_root / workspace_id).is_dir(),
                "startup must preserve the workspace represented by the pinned marker",
            )
        finally:
            if marker_path.is_symlink():
                marker_path.unlink()
            if pinned_path.exists():
                os.replace(pinned_path, marker_path)
            if replacement_path.exists():
                replacement_path.unlink()
            if journal_path.exists():
                journal_path.unlink()

    def test_rec_024b_release_rejects_symlink_pending_marker(self):
        """TEST-ID: REC-024B"""
        workspace_id = self.workspace.workspace_id
        record_path = self.store.workspace_records_root / f"{workspace_id}.json"
        marker_path = self.store.workspace_records_root / f"{workspace_id}.pending-transaction"
        replacement_record_path = self.root / "release-created-record.json"
        marker_target = self.root / "pending-marker-target"

        self._close_workspace_fd()

        record = self.store._read_trusted_workspace_record(record_path)
        record["state"] = "created"
        replacement_record_path.write_text(
            json.dumps(record, sort_keys=True),
            encoding="utf-8",
        )
        replacement_record_path.chmod(0o400)
        os.replace(replacement_record_path, record_path)

        marker_target.write_text(self.transaction_id, encoding="ascii")
        marker_target.chmod(0o600)
        os.symlink(marker_target, marker_path)

        try:
            with self.assertRaises(ProjectStoreError):
                self.store.release_bound_workspace(
                    workspace_id=workspace_id,
                    executor_uid=os.getuid(),
                )

            self.assertTrue(marker_path.is_symlink())
            self.assertTrue(
                (self.store.workspaces_root / workspace_id).is_dir(),
                "release must preserve workspace when its pending marker is unsafe",
            )
            self.assertEqual(
                self.store._read_trusted_workspace_record(record_path)["state"],
                "created",
            )
        finally:
            if marker_path.is_symlink():
                marker_path.unlink()

    def test_rec_023_startup_recovery_reads_pinned_ownership_record(self):
        """TEST-ID: REC-023"""
        workspace_id = self.workspace.workspace_id
        record_path = self.store.workspace_records_root / f"{workspace_id}.json"
        pinned_path = self.root / "startup-record-original.json"
        replacement_path = self.root / "startup-record-replacement.json"

        original_payload = record_path.read_bytes()
        replacement_record = json.loads(original_payload.decode("utf-8"))
        replacement_record["workspace_id"] = "forged-workspace-identity"
        replacement_path.write_text(
            json.dumps(replacement_record, sort_keys=True),
            encoding="utf-8",
        )
        replacement_path.chmod(0o400)

        original_open = os.open
        original_read_text = Path.read_text
        replacement_done = False

        def replace_record_name():
            nonlocal replacement_done
            if replacement_done:
                return
            os.replace(record_path, pinned_path)
            os.symlink(replacement_path, record_path)
            replacement_done = True

        def gated_open(path_arg, flags, *args, **kwargs):
            descriptor = original_open(path_arg, flags, *args, **kwargs)
            if (
                Path(path_arg) == record_path
                and (flags & os.O_ACCMODE) == os.O_RDONLY
            ):
                replace_record_name()
            return descriptor

        def gated_read_text(path_arg, *args, **kwargs):
            if Path(path_arg) == record_path:
                replace_record_name()
            return original_read_text(path_arg, *args, **kwargs)

        try:
            with (
                patch("nexbridge_agent.project_store.os.open", side_effect=gated_open),
                patch.object(Path, "read_text", gated_read_text),
            ):
                self.store._recover_orphaned_workspaces()

            self.assertTrue(replacement_done)
            self.assertTrue(record_path.is_symlink())
            self.assertEqual(pinned_path.read_bytes(), original_payload)
            self.assertTrue(
                (self.store.workspaces_root / workspace_id).is_dir(),
                "startup recovery must preserve the workspace represented by the pinned record",
            )
        finally:
            if record_path.is_symlink():
                record_path.unlink()
            if pinned_path.exists():
                os.replace(pinned_path, record_path)
            if replacement_path.exists():
                replacement_path.unlink()

    def test_rec_022_release_reads_pinned_ownership_record(self):
        """TEST-ID: REC-022"""
        workspace_id = self.workspace.workspace_id
        record_path = self.store.workspace_records_root / f"{workspace_id}.json"
        pinned_path = self.root / "workspace-record-original.json"
        replacement_path = self.root / "workspace-record-replacement.json"

        original_payload = record_path.read_bytes()
        replacement_record = json.loads(original_payload.decode("utf-8"))
        replacement_record["state"] = "created"
        replacement_path.write_text(
            json.dumps(replacement_record, sort_keys=True),
            encoding="utf-8",
        )
        replacement_path.chmod(0o400)

        original_open = os.open
        original_lstat = Path.lstat
        replacement_done = False

        def replace_record_name():
            nonlocal replacement_done
            if replacement_done:
                return
            os.replace(record_path, pinned_path)
            os.symlink(replacement_path, record_path)
            replacement_done = True

        def gated_open(path_arg, flags, *args, **kwargs):
            descriptor = original_open(path_arg, flags, *args, **kwargs)
            if (
                Path(path_arg) == record_path
                and (flags & os.O_ACCMODE) == os.O_RDONLY
            ):
                replace_record_name()
            return descriptor

        def gated_lstat(path_arg, *args, **kwargs):
            info = original_lstat(path_arg, *args, **kwargs)
            if Path(path_arg) == record_path:
                replace_record_name()
            return info

        try:
            with (
                patch("nexbridge_agent.project_store.os.open", side_effect=gated_open),
                patch.object(Path, "lstat", gated_lstat),
            ):
                released = self.store.release_bound_workspace(
                    workspace_id=workspace_id,
                    executor_uid=os.getuid(),
                )

            self.assertTrue(replacement_done)
            self.assertFalse(released, "release must honor the original opened record, not the created symlink target")
            self.assertTrue((self.store.workspaces_root / workspace_id).is_dir())
            self.assertEqual(pinned_path.read_bytes(), original_payload)
        finally:
            if record_path.is_symlink():
                record_path.unlink()
            if pinned_path.exists():
                os.replace(pinned_path, record_path)
            if replacement_path.exists():
                replacement_path.unlink()

    def test_rec_021_snapshot_manifest_reader_uses_one_pinned_file_descriptor(self):
        """TEST-ID: REC-021"""
        metadata_path = self.store.snapshots_root / self.snapshot.snapshot_id / "manifest.json"
        pinned_path = self.root / "manifest-original.json"
        replacement_path = self.root / "manifest-replacement.json"

        original_payload = metadata_path.read_bytes()
        replacement_record = json.loads(original_payload.decode("utf-8"))
        replacement_record["snapshot_id"] = "attacker-replacement"
        replacement_path.write_text(
            json.dumps(replacement_record, sort_keys=True),
            encoding="utf-8",
        )
        replacement_path.chmod(0o400)

        original_open = os.open
        original_read_text = Path.read_text
        replacement_done = False

        def replace_manifest_name():
            nonlocal replacement_done
            if replacement_done:
                return
            os.replace(metadata_path, pinned_path)
            os.symlink(replacement_path, metadata_path)
            replacement_done = True

        def gated_open(path_arg, flags, *args, **kwargs):
            descriptor = original_open(path_arg, flags, *args, **kwargs)
            if (
                Path(path_arg) == metadata_path
                and (flags & os.O_ACCMODE) == os.O_RDONLY
            ):
                replace_manifest_name()
            return descriptor

        def gated_read_text(path_arg, *args, **kwargs):
            if Path(path_arg) == metadata_path:
                replace_manifest_name()
            return original_read_text(path_arg, *args, **kwargs)

        try:
            with (
                patch("nexbridge_agent.project_store.os.open", side_effect=gated_open),
                patch.object(Path, "read_text", gated_read_text),
            ):
                workspace_path = self.store.create_workspace(self.snapshot.snapshot_id)

            self.assertTrue(replacement_done)
            self.assertTrue(workspace_path.is_dir())
            self.assertEqual(
                pinned_path.read_bytes(),
                original_payload,
            )
        finally:
            if metadata_path.is_symlink():
                metadata_path.unlink()
            if pinned_path.exists():
                os.replace(pinned_path, metadata_path)
            if replacement_path.exists():
                replacement_path.unlink()

    def test_rec_020_journal_reader_uses_one_pinned_file_descriptor(self):
        """TEST-ID: REC-020"""
        journal_path = self.store.transactions_root / f"{self.transaction_id}.json"
        pinned_path = self.root / "journal-original.json"
        replacement_path = self.root / "journal-replacement.json"

        original_record = {
            "transaction_id": self.transaction_id,
            "workspace_id": self.workspace.workspace_id,
            "project_id": "demo",
            "snapshot_id": self.snapshot.snapshot_id,
            "digest": self.snapshot.digest,
            "source_generation": self.snapshot.source_generation,
            "process_id": self.process_id,
            "executor_uid": os.getuid(),
            "execution_status": "completed",
            "state": "failed",
            "reason": "original-inode",
        }
        replacement_record = dict(original_record)
        replacement_record["reason"] = "replacement-symlink-target"

        self.store._write_publication_journal(self.transaction_id, original_record)
        replacement_path.write_text(
            json.dumps(replacement_record, sort_keys=True),
            encoding="utf-8",
        )
        replacement_path.chmod(0o600)

        original_open = os.open
        original_lstat = Path.lstat
        replacement_done = False

        def replace_journal_name():
            nonlocal replacement_done
            if replacement_done:
                return
            os.replace(journal_path, pinned_path)
            os.symlink(replacement_path, journal_path)
            replacement_done = True

        def gated_open(path_arg, flags, *args, **kwargs):
            descriptor = original_open(path_arg, flags, *args, **kwargs)
            if (
                Path(path_arg) == journal_path
                and flags & os.O_ACCMODE == os.O_RDONLY
            ):
                replace_journal_name()
            return descriptor

        def gated_lstat(path_arg, *args, **kwargs):
            info = original_lstat(path_arg, *args, **kwargs)
            if Path(path_arg) == journal_path:
                replace_journal_name()
            return info

        try:
            with (
                patch("nexbridge_agent.project_store.os.open", side_effect=gated_open),
                patch.object(Path, "lstat", gated_lstat),
            ):
                record = self.store._read_publication_journal(self.transaction_id)

            self.assertTrue(replacement_done)
            self.assertEqual(record["reason"], "original-inode")
            self.assertEqual(
                pinned_path.read_text(encoding="utf-8"),
                json.dumps(original_record, sort_keys=True, separators=(",", ":")),
            )
        finally:
            if journal_path.is_symlink():
                journal_path.unlink()
            if pinned_path.exists():
                os.replace(pinned_path, journal_path)
            if replacement_path.exists():
                replacement_path.unlink()
            if journal_path.exists():
                journal_path.unlink()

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
