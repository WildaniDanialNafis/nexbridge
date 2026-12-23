from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.project_store import ProjectStore, ProjectStoreError


class ProjectStoreSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.store_root = self.root / "store"
        self.source.mkdir(mode=0o700)
        self.store_root.mkdir(mode=0o700)
        self.project = self.source / "demo"
        self.project.mkdir()
        (self.project / "package.json").write_text('{"scripts":{"test":"echo ok"}}', encoding="utf-8")
        (self.project / "run.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        (self.project / "run.sh").chmod(0o755)
        self.store = ProjectStore(source_root=self.source, store_root=self.store_root)

    def tearDown(self):
        self.temporary.cleanup()

    def test_project_store_requires_membership_in_workspace_group(self):
        store_root = self.root / "untrusted-workspace-group-store"
        store_root.mkdir(mode=0o700)
        unavailable_gid = max({os.getegid(), *os.getgroups()}) + 10000
        with self.assertRaises(PermissionError):
            ProjectStore(
                source_root=self.source,
                store_root=store_root,
                workspace_gid=unavailable_gid,
            )

    def test_snapshot_is_content_addressed_and_read_only(self):
        snapshot = self.store.create_snapshot("demo")
        self.assertEqual(len(snapshot.digest), 64)
        self.assertEqual(len(snapshot.source_generation), 64)
        self.assertNotEqual(snapshot.source_generation, snapshot.digest)
        snapshot_root = self.store.snapshots_root / snapshot.snapshot_id
        tree = snapshot_root / "tree"
        self.assertEqual(tree.stat().st_mode & 0o777, 0o555)
        self.assertEqual((tree / "package.json").stat().st_mode & 0o777, 0o444)
        self.assertEqual((tree / "run.sh").stat().st_mode & 0o777, 0o555)
        self.assertEqual(snapshot.file_count, 2)

    def test_source_generation_is_stable_without_source_changes(self):
        first = self.store.create_snapshot("demo")
        second = self.store.create_snapshot("demo")
        self.assertEqual(first.digest, second.digest)
        self.assertEqual(first.source_generation, second.source_generation)

    def test_source_generation_detects_aba_content_restoration(self):
        original = (self.project / "package.json").read_text(encoding="utf-8")
        first = self.store.create_snapshot("demo")
        (self.project / "package.json").write_text('{"temporary":true}', encoding="utf-8")
        (self.project / "package.json").write_text(original, encoding="utf-8")
        second = self.store.create_snapshot("demo")
        self.assertEqual(first.digest, second.digest)
        self.assertNotEqual(first.source_generation, second.source_generation)

    def test_inspects_script_from_digest_bound_snapshot(self):
        snapshot = self.store.create_snapshot("demo")
        script_body, package_sha256 = self.store.inspect_package_script(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            script_name="test",
        )
        self.assertEqual(script_body, "echo ok")
        self.assertEqual(len(package_sha256), 64)

    def test_snapshot_script_inspection_rejects_wrong_binding(self):
        snapshot = self.store.create_snapshot("demo")
        with self.assertRaises(ProjectStoreError):
            self.store.inspect_package_script(
                project_id="demo",
                snapshot_id=snapshot.snapshot_id,
                digest="0" * 64,
                source_generation=snapshot.source_generation,
                script_name="test",
            )

    def test_snapshot_script_inspection_rejects_tampered_snapshot(self):
        snapshot = self.store.create_snapshot("demo")
        package = self.store.snapshots_root / snapshot.snapshot_id / "tree" / "package.json"
        package.chmod(0o644)
        package.write_text('{"scripts":{"test":"malicious"}}', encoding="utf-8")
        with self.assertRaises(ProjectStoreError):
            self.store.inspect_package_script(
                project_id="demo",
                snapshot_id=snapshot.snapshot_id,
                digest=snapshot.digest,
                source_generation=snapshot.source_generation,
                script_name="test",
            )

    def test_workspace_is_distinct_and_writable(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_workspace(snapshot.snapshot_id)
        self.assertNotEqual(workspace, self.store.snapshots_root / snapshot.snapshot_id / "tree")
        self.assertEqual((workspace / "package.json").stat().st_mode & 0o777, 0o660)
        (workspace / "package.json").write_text('{"changed":true}', encoding="utf-8")
        self.assertIn("scripts", (self.store.snapshots_root / snapshot.snapshot_id / "tree" / "package.json").read_text())

    def test_workspace_entries_use_only_the_dedicated_group(self):
        (self.project / "nested").mkdir()
        (self.project / "nested" / "note.txt").write_text("workspace", encoding="utf-8")
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_workspace(snapshot.snapshot_id)
        self.assertEqual(workspace.stat().st_gid, self.store.workspace_gid)
        self.assertEqual(workspace.stat().st_mode & 0o777, 0o770)
        self.assertEqual((workspace / "nested").stat().st_gid, self.store.workspace_gid)
        self.assertEqual((workspace / "nested").stat().st_mode & 0o777, 0o770)
        self.assertEqual((workspace / "nested" / "note.txt").stat().st_gid, self.store.workspace_gid)
        self.assertEqual((workspace / "package.json").stat().st_gid, self.store.workspace_gid)

    def test_bound_workspace_requires_exact_snapshot_identity(self):
        snapshot = self.store.create_snapshot("demo")
        with self.assertRaises(ProjectStoreError):
            self.store.create_bound_workspace(
                project_id="demo",
                snapshot_id=snapshot.snapshot_id,
                digest="0" * 64,
                source_generation=snapshot.source_generation,
                executor_uid=993,
            )
        with self.assertRaises(ProjectStoreError):
            self.store.create_bound_workspace(
                project_id="other",
                snapshot_id=snapshot.snapshot_id,
                digest=snapshot.digest,
                source_generation=snapshot.source_generation,
                executor_uid=993,
            )
        self.assertEqual(list(self.store.workspaces_root.iterdir()), [])
        self.assertEqual(list(self.store.workspace_records_root.iterdir()), [])

    def test_bound_workspace_records_only_opaque_identity_and_executor(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        self.assertRegex(workspace.workspace_id, r"^[A-Za-z0-9_-]{16,64}$")
        self.assertFalse(hasattr(workspace, "path"))
        record = self.store.workspace_records_root / f"{workspace.workspace_id}.json"
        self.assertEqual(record.stat().st_mode & 0o777, 0o400)
        self.assertIn('"executor_uid":993', record.read_text(encoding="utf-8"))

    def test_bound_workspace_fd_is_opened_only_for_exact_record_binding(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        descriptor = self.store.open_bound_workspace_fd(
            workspace_id=workspace.workspace_id,
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        try:
            info = os.fstat(descriptor)
            self.assertEqual(info.st_uid, os.geteuid())
            self.assertEqual(info.st_gid, self.store.workspace_gid)
            self.assertEqual(info.st_mode & 0o777, 0o770)
        finally:
            os.close(descriptor)
        with self.assertRaises(PermissionError):
            self.store.open_bound_workspace_fd(
                workspace_id=workspace.workspace_id,
                project_id="demo",
                snapshot_id=snapshot.snapshot_id,
                digest="0" * 64,
                source_generation=snapshot.source_generation,
                executor_uid=993,
            )

    def test_snapshot_and_workspace_files_use_distinct_inodes(self):
        snapshot = self.store.create_snapshot("demo")
        snapshot_tree = self.store.snapshots_root / snapshot.snapshot_id / "tree"
        workspace = self.store.create_workspace(snapshot.snapshot_id)

        source_info = (self.project / "package.json").stat()
        snapshot_info = (snapshot_tree / "package.json").stat()
        workspace_info = (workspace / "package.json").stat()

        self.assertEqual(source_info.st_dev, snapshot_info.st_dev)
        self.assertEqual(source_info.st_dev, workspace_info.st_dev)
        self.assertNotEqual(
            (source_info.st_dev, source_info.st_ino),
            (snapshot_info.st_dev, snapshot_info.st_ino),
            "Snapshot must copy source bytes into a new inode, not preserve a hardlink.",
        )
        self.assertNotEqual(
            (source_info.st_dev, source_info.st_ino),
            (workspace_info.st_dev, workspace_info.st_ino),
            "Executor workspace must not alias the owner source inode.",
        )
        self.assertNotEqual(
            (snapshot_info.st_dev, snapshot_info.st_ino),
            (workspace_info.st_dev, workspace_info.st_ino),
            "Writable workspace must not alias the immutable snapshot inode.",
        )

    def test_rejects_symlinked_directory_without_scanning_its_target(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("not part of project", encoding="utf-8")
        (self.project / "linked-directory").symlink_to(outside, target_is_directory=True)

        with self.assertRaises(ProjectStoreError):
            self.store.create_snapshot("demo")

    def test_rejects_socket_files_as_special_entries(self):
        import socket

        socket_path = self.project / "socket-entry"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(socket_path))
            with self.assertRaises(ProjectStoreError):
                self.store.create_snapshot("demo")
        finally:
            listener.close()
            socket_path.unlink(missing_ok=True)

    def test_rejects_non_normalized_unicode_path_names(self):
        decomposed_name = "e" + chr(0x0301) + ".txt"
        (self.project / decomposed_name).write_text("ambiguous name", encoding="utf-8")

        with self.assertRaises(ProjectStoreError):
            self.store.create_snapshot("demo")

    def test_rejects_symlink_and_hardlink_inputs(self):
        (self.project / "linked").symlink_to(self.project / "package.json")
        with self.assertRaises(ProjectStoreError):
            self.store.create_snapshot("demo")
        (self.project / "linked").unlink()
        os.link(self.project / "package.json", self.project / "hard-linked")
        with self.assertRaises(ProjectStoreError):
            self.store.create_snapshot("demo")

    def test_rejects_special_files(self):
        os.mkfifo(self.project / "pipe")
        with self.assertRaises(ProjectStoreError):
            self.store.create_snapshot("demo")

    def test_rejects_file_and_total_size_limits(self):
        small_store_root = self.root / "small-store"
        small_store_root.mkdir(mode=0o700)
        store = ProjectStore(
            source_root=self.source,
            store_root=small_store_root,
            max_file_bytes=8,
            max_total_bytes=8,
        )
        with self.assertRaises(ProjectStoreError):
            store.create_snapshot("demo")

    def test_rejects_entry_count_limit(self):
        limited_store_root = self.root / "limited-store"
        limited_store_root.mkdir(mode=0o700)
        store = ProjectStore(
            source_root=self.source,
            store_root=limited_store_root,
            max_files=1,
        )
        with self.assertRaises(ProjectStoreError):
            store.create_snapshot("demo")

    def test_rejects_source_mutation_during_snapshot(self):
        original = self.store._copy_tree

        def mutate_after_copy(source_fd, destination_fd, device):
            original(source_fd, destination_fd, device)
            (self.project / "package.json").write_text('{"changed during capture":true}', encoding="utf-8")

        with patch.object(self.store, "_copy_tree", side_effect=mutate_after_copy):
            with self.assertRaises(ProjectStoreError):
                self.store.create_snapshot("demo")

    def test_rejects_snapshot_tampering_before_workspace_creation(self):
        snapshot = self.store.create_snapshot("demo")
        target = self.store.snapshots_root / snapshot.snapshot_id / "tree" / "package.json"
        target.chmod(0o644)
        target.write_text('{"tampered":true}', encoding="utf-8")
        with self.assertRaises(ProjectStoreError):
            self.store.create_workspace(snapshot.snapshot_id)

    def test_rejects_extended_acl_on_private_store_root(self):
        with patch(
            "nexbridge_agent.project_store.reject_extended_acl",
            side_effect=PermissionError("unexpected ACL"),
        ):
            with self.assertRaises(PermissionError):
                ProjectStore(source_root=self.source, store_root=self.store_root)

    def test_rejects_store_root_inside_source_root(self):
        nested = self.source / "nested-store"
        nested.mkdir()
        with self.assertRaises(ValueError):
            ProjectStore(source_root=self.source, store_root=nested)

    def test_rejects_invalid_project_and_snapshot_identifiers(self):
        for value in ("../demo", "/demo", "", "a/b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.create_snapshot(value)
        for value in ("../snapshot", "/snapshot", ""):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.create_workspace(value)


    def test_rejects_bind_mount_crossing_inside_source_project(self):
        """TEST-ID: ISO-007

        The real kernel bind-mount integration is exercised by trusted HOST-007.
        Keep this Agent unit test unprivileged by injecting a distinct statx
        mount ID for a child entry and verifying the snapshot traversal rejects it.
        """
        mountpoint = self.project / "mounted"
        mountpoint.mkdir()

        def mount_id_for_entry(_parent_fd, name):
            return 2 if name == "mounted" else 1

        with (
            patch.object(ProjectStore, "_mount_id_for_fd", return_value=1),
            patch.object(ProjectStore, "_mount_id_at", side_effect=mount_id_for_entry),
        ):
            with self.assertRaisesRegex(ProjectStoreError, "bind mounts and mount crossings"):
                self.store.create_snapshot("demo")

    def test_workspace_cannot_be_released_while_a_process_is_active(self):
        """TEST-ID: ISO-015"""
        snapshot = self.store.create_snapshot("demo")
        record = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=os.geteuid(),
        )
        workspace_path = self.store.workspaces_root / record.workspace_id
        process = subprocess.Popen(
            [os.sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=workspace_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            released = self.store.release_bound_workspace(
                workspace_id=record.workspace_id,
                executor_uid=os.geteuid(),
            )
            self.assertFalse(
                released,
                "Project Store released a workspace while a child process still had it as cwd.",
            )
        finally:
            process.terminate()
            process.wait(timeout=5)

    def test_opened_workspace_is_retained_while_executor_process_survives_store_restart(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=os.geteuid(),
        )
        descriptor = self.store.open_bound_workspace_fd(
            workspace_id=workspace.workspace_id,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            digest=workspace.digest,
            source_generation=workspace.source_generation,
            executor_uid=os.geteuid(),
        )
        process = subprocess.Popen(
            [
                os.sys.executable,
                "-c",
                "import os,sys,time; fd=int(sys.argv[1]); f=os.open('package.json',os.O_RDONLY,dir_fd=fd); print(os.read(f,4096).decode(),flush=True); time.sleep(30)",
                str(descriptor),
            ],
            pass_fds=(descriptor,),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        try:
            self.assertIn("scripts", process.stdout.readline())
            restarted = ProjectStore(source_root=self.source, store_root=self.store_root)
            released = restarted.release_bound_workspace(
                workspace_id=workspace.workspace_id,
                executor_uid=os.geteuid(),
            )
            self.assertFalse(released)
            self.assertIsNone(process.poll())
            self.assertTrue((restarted.workspaces_root / workspace.workspace_id).is_dir())
            self.assertEqual(os.fstat(descriptor).st_ino, (restarted.workspaces_root / workspace.workspace_id).stat().st_ino)
        finally:
            process.terminate()
            process.wait(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
            os.close(descriptor)

    def test_cleanup_refuses_active_process_and_pending_transaction(self):
        """TEST-ID: REC-010"""
        snapshot = self.store.create_snapshot("demo")
        record = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=os.geteuid(),
        )
        workspace_path = self.store.workspaces_root / record.workspace_id
        pending_transaction = self.store.workspace_records_root / f"{record.workspace_id}.pending-transaction"
        pending_transaction.write_text("pending", encoding="utf-8")
        pending_transaction.chmod(0o600)
        process = subprocess.Popen(
            [os.sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=workspace_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            released = self.store.release_bound_workspace(
                workspace_id=record.workspace_id,
                executor_uid=os.geteuid(),
            )
            self.assertFalse(released, "Cleanup removed a workspace with an active process and pending transaction.")
            self.assertTrue(workspace_path.exists())
            self.assertTrue(pending_transaction.exists())
        finally:
            process.terminate()
            process.wait(timeout=5)

    def test_concurrent_workspace_release_is_idempotent_under_retry(self):
        """TEST-ID: REC-012"""
        snapshot = self.store.create_snapshot("demo")
        record = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=os.geteuid(),
        )
        barrier = threading.Barrier(3)
        results = []
        failures = []

        def release():
            barrier.wait(timeout=5)
            try:
                results.append(self.store.release_bound_workspace(
                    workspace_id=record.workspace_id,
                    executor_uid=os.geteuid(),
                ))
            except Exception as exc:
                failures.append(exc)

        workers = [threading.Thread(target=release) for _ in range(2)]
        for worker in workers:
            worker.start()
        barrier.wait(timeout=5)
        for worker in workers:
            worker.join(timeout=5)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(failures, [])
        self.assertCountEqual(results, [True, False])

    def test_startup_fails_closed_and_retains_workspace_when_ownership_record_is_missing(self):
        snapshot = self.store.create_snapshot("demo")
        orphan = self.store.create_workspace(snapshot.snapshot_id)
        workspace_fd = os.open(orphan, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaisesRegex(ProjectStoreError, "ownership record is missing"):
                ProjectStore(source_root=self.source, store_root=self.store_root)
            self.assertTrue(orphan.is_dir())
            self.assertTrue(os.fstat(workspace_fd).st_ino == orphan.stat().st_ino)
        finally:
            os.close(workspace_fd)

    def test_startup_fails_closed_and_retains_record_when_workspace_path_is_missing(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        record_path = self.store.workspace_records_root / f"{workspace.workspace_id}.json"
        self.store._remove_staging(self.store.workspaces_root / workspace.workspace_id)

        with self.assertRaisesRegex(ProjectStoreError, "directory is missing"):
            ProjectStore(source_root=self.source, store_root=self.store_root)
        self.assertTrue(record_path.is_file())

    def test_startup_fails_closed_on_legacy_workspace_record_version(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        record_path = self.store.workspace_records_root / f"{workspace.workspace_id}.json"
        record_path.chmod(0o600)
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["version"] = 0
        record_path.write_text(json.dumps(record), encoding="utf-8")
        record_path.chmod(0o400)

        with self.assertRaises(ProjectStoreError):
            ProjectStore(source_root=self.source, store_root=self.store_root)
        self.assertTrue((self.store.workspaces_root / workspace.workspace_id).is_dir())

    def test_startup_fails_closed_when_workspace_record_read_fails(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        record_path = self.store.workspace_records_root / f"{workspace.workspace_id}.json"
        original_open = os.open

        def fail_record_open(path, *args, **kwargs):
            if Path(path) == record_path:
                raise OSError("simulated record I/O failure")
            return original_open(path, *args, **kwargs)

        with patch("nexbridge_agent.project_store.os.open", side_effect=fail_record_open):
            with self.assertRaises(ProjectStoreError):
                ProjectStore(source_root=self.source, store_root=self.store_root)
        self.assertTrue((self.store.workspaces_root / workspace.workspace_id).is_dir())

    def test_safe_removal_rejects_symlink_and_preserves_external_target(self):
        target = self.root / "outside"
        target.mkdir()
        (target / "keep.txt").write_text("keep", encoding="utf-8")
        staging = self.store.staging_root / "workspace-1234567890123456"
        staging.mkdir()
        (staging / "link").symlink_to(target, target_is_directory=True)

        with self.assertRaises(ProjectStoreError):
            self.store._remove_staging(staging)
        self.assertTrue((target / "keep.txt").is_file())
        self.assertTrue(staging.is_dir())

    def test_safe_removal_rejects_hardlink_and_preserves_external_link(self):
        outside = self.root / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        staging = self.store.staging_root / "workspace-1234567890123456"
        staging.mkdir()
        os.link(outside, staging / "linked.txt")

        with self.assertRaisesRegex(ProjectStoreError, "hard-linked"):
            self.store._remove_staging(staging)
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep")
        self.assertTrue(staging.is_dir())

    def test_safe_removal_rejects_mount_crossing(self):
        staging = self.store.staging_root / "workspace-1234567890123456"
        staging.mkdir()
        (staging / "nested").mkdir()
        original = ProjectStore._mount_id_at

        def fake_mount_id(parent_fd, name):
            if name == "nested":
                return 999999
            return original(parent_fd, name)

        with patch.object(ProjectStore, "_mount_id_at", side_effect=fake_mount_id):
            with self.assertRaisesRegex(ProjectStoreError, "mount boundary"):
                self.store._remove_staging(staging)
        self.assertTrue(staging.is_dir())

    def test_safe_removal_rejects_paths_outside_configured_roots(self):
        outside = self.root / "outside"
        outside.mkdir()
        with self.assertRaisesRegex(ProjectStoreError, "outside a configured"):
            self.store._remove_staging(outside)
        self.assertTrue(outside.is_dir())

    def test_startup_removes_committed_publication_pending_marker(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        transaction_id = "abcdef0123456789abcdef0123456789"
        marker = self.store.workspace_records_root / f"{workspace.workspace_id}.pending-transaction"
        marker.write_text(transaction_id, encoding="ascii")
        marker.chmod(0o600)
        self.store._write_publication_journal(
            transaction_id,
            {
                "transaction_id": transaction_id,
                "workspace_id": workspace.workspace_id,
                "project_id": workspace.project_id,
                "snapshot_id": workspace.snapshot_id,
                "digest": workspace.digest,
                "source_generation": workspace.source_generation,
                "process_id": "0123456789abcdef0123456789abcdef",
                "executor_uid": os.getuid(),
                "execution_status": "completed",
                "state": "committed",
                "stage_name": f".nexbridge-stage-{transaction_id}",
                "original_inode": [1, 1],
                "created_at_ns": 1,
                "stage_inode": [1, 1],
                "source_inode": [1, 1],
                "retained_name": f"old-{transaction_id}",
            },
        )

        ProjectStore(source_root=self.source, store_root=self.store_root)

        self.assertFalse(marker.exists())
        self.assertTrue((self.store.workspaces_root / workspace.workspace_id).is_dir())

    def test_startup_fails_closed_on_corrupt_stale_workspace_record(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        workspace_path = self.store.workspaces_root / workspace.workspace_id
        self.store._remove_staging(workspace_path)
        record_path = self.store.workspace_records_root / f"{workspace.workspace_id}.json"
        record_path.chmod(0o600)
        record_path.write_text("{invalid", encoding="ascii")
        record_path.chmod(0o400)

        with self.assertRaises(ProjectStoreError):
            ProjectStore(source_root=self.source, store_root=self.store_root)

    def test_startup_fails_closed_on_symlink_pending_publication_marker(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=993,
        )
        marker = self.store.workspace_records_root / f"{workspace.workspace_id}.pending-transaction"
        marker.symlink_to(self.store.workspace_records_root / f"{workspace.workspace_id}.json")

        with self.assertRaises(ProjectStoreError):
            ProjectStore(source_root=self.source, store_root=self.store_root)

    def test_startup_fails_closed_on_untrusted_workspace_entry(self):
        target = self.store.workspaces_root / "workspace_untrusted_entry"
        target.symlink_to(self.project, target_is_directory=True)

        with self.assertRaises(ProjectStoreError):
            ProjectStore(source_root=self.source, store_root=self.store_root)

if __name__ == "__main__":
    unittest.main()
