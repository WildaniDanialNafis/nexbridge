from __future__ import annotations

import fcntl
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from nexbridge_agent.project_store import ProjectStore
from nexbridge_agent.project_store_client import BoundWorkspace, ProjectStoreClient
from nexbridge_agent.project_store_service import ProjectStoreUnixServer


class ProjectStoreClientTest(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("Project Store client tests require a non-root identity.")
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.source = root / "source"
        self.store_root = root / "store"
        self.runtime = root / "runtime"
        self.source.mkdir(mode=0o700)
        self.store_root.mkdir(mode=0o700)
        self.runtime.mkdir(mode=0o710)
        self.runtime.chmod(0o710)
        project = self.source / "demo"
        project.mkdir()
        (project / "package.json").write_text(
            '{"scripts":{"build":"next build"}}',
            encoding="utf-8",
        )
        self.socket_path = self.runtime / "project-store.sock"
        self.server = ProjectStoreUnixServer(
            socket_path=self.socket_path,
            store=ProjectStore(source_root=self.source, store_root=self.store_root),
            allowed_projects={"demo"},
            broker_uid=os.getuid(),
            executor_uid=os.getuid() + 1,
            socket_gid=os.getgid(),
        )

    def tearDown(self):
        self.temporary.cleanup()

    def _start(self):
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(0.1)
                    probe.connect(str(self.socket_path))
                break
            except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                time.sleep(0.01)
        else:
            self.fail("Project Store socket did not become ready.")
        return thread

    def test_broker_client_returns_script_bound_to_verified_snapshot(self):
        thread = self._start()
        try:
            client = ProjectStoreClient(
                socket_path=self.socket_path,
                expected_uid=os.getuid(),
            )
            inspected = client.inspect_script(project_id="demo", script_name="build")
            self.assertEqual(inspected.project_id, "demo")
            self.assertEqual(inspected.script_name, "build")
            self.assertEqual(inspected.script_body, "next build")
            self.assertEqual(len(inspected.snapshot_id), 24)
            self.assertEqual(len(inspected.digest), 64)
            self.assertEqual(len(inspected.source_generation), 64)
            self.assertEqual(len(inspected.package_json_sha256), 64)
        finally:
            self.server.stop()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())

    def test_broker_client_cannot_open_executor_workspace_fd(self):
        thread = self._start()
        try:
            client = ProjectStoreClient(
                socket_path=self.socket_path,
                expected_uid=os.getuid(),
            )
            snapshot = client.create_snapshot(project_id="demo")
            self.assertEqual(snapshot.project_id, "demo")
            self.assertGreaterEqual(snapshot.file_count, 1)
            workspace = client.create_workspace(snapshot, executor_uid=os.getuid() + 1)
            self.assertEqual(workspace.snapshot_id, snapshot.snapshot_id)
            with self.assertRaisesRegex(
                PermissionError,
                r"workspace open \(not_authorized\)",
            ):
                client.open_workspace(workspace)
        finally:
            self.server.stop()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())

    def test_executor_client_opens_only_executor_owned_workspace_directory_fd(self):
        server = ProjectStoreUnixServer(
            socket_path=self.socket_path,
            store=self.server.store,
            allowed_projects={"demo"},
            broker_uid=os.getuid() + 1,
            executor_uid=os.getuid(),
            socket_gid=os.getgid(),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(0.1)
                    probe.connect(str(self.socket_path))
                break
            except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                time.sleep(0.01)
        else:
            server.stop()
            self.fail("Project Store socket did not become ready.")

        descriptor = None
        try:
            snapshot = server.store.create_snapshot("demo")
            workspace = server.store.create_bound_workspace(
                project_id=snapshot.project_id,
                snapshot_id=snapshot.snapshot_id,
                digest=snapshot.digest,
                source_generation=snapshot.source_generation,
                executor_uid=os.getuid(),
            )
            client = ProjectStoreClient(
                socket_path=self.socket_path,
                expected_uid=os.getuid(),
            )
            client_workspace = BoundWorkspace(
                workspace_id=workspace.workspace_id,
                project_id=workspace.project_id,
                snapshot_id=workspace.snapshot_id,
                digest=workspace.digest,
                source_generation=workspace.source_generation,
                executor_uid=workspace.executor_uid,
            )
            descriptor = client.open_workspace(client_workspace)
            metadata = os.fstat(descriptor)
            self.assertTrue(stat.S_ISDIR(metadata.st_mode))
            self.assertEqual(metadata.st_uid, os.getuid())
            self.assertTrue(fcntl.fcntl(descriptor, fcntl.F_GETFD) & fcntl.FD_CLOEXEC)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            server.stop()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())

    def test_client_rejects_wrong_project_store_peer_uid(self):
        thread = self._start()
        try:
            client = ProjectStoreClient(
                socket_path=self.socket_path,
                expected_uid=os.getuid() + 1,
            )
            with self.assertRaisesRegex(PermissionError, "configured Project Store identity"):
                client.inspect_script(project_id="demo", script_name="build")
        finally:
            self.server.stop()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
