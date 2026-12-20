from __future__ import annotations

import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from nexbridge_agent.project_store import ProjectStore
from nexbridge_agent.project_store_service import ProjectStoreUnixServer
from nexbridge_agent.project_store_protocol import ProjectStoreRequest
from nexbridge_agent.unix_ipc import PeerCredentials, receive_json, receive_json_with_fd, send_json


class ProjectStoreUnixServerTest(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("Project Store service tests require a non-root service identity.")
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.store_root = self.root / "store"
        self.runtime = self.root / "runtime"
        self.source.mkdir(mode=0o700)
        self.store_root.mkdir(mode=0o700)
        self.runtime.mkdir(mode=0o700)
        self.runtime.chmod(0o710)
        self.project = self.source / "demo"
        self.project.mkdir()
        (self.project / "package.json").write_text('{"scripts":{"test":"echo ok"}}', encoding="utf-8")
        self.store = ProjectStore(source_root=self.source, store_root=self.store_root)
        self.socket_path = self.runtime / "project-store.sock"
        self.broker_uid = os.getuid()
        self.executor_uid = self.broker_uid + 1
        self.server = ProjectStoreUnixServer(
            socket_path=self.socket_path,
            store=self.store,
            allowed_projects={"demo"},
            broker_uid=self.broker_uid,
            executor_uid=self.executor_uid,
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

    def _request(self, value):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(self.socket_path))
            send_json(client, value)
            return receive_json(client)

    def test_broker_can_create_allowlisted_snapshot_over_authenticated_socket(self):
        thread = self._start()
        try:
            response = self._request({
                "version": 1,
                "request_id": "snapshot-001",
                "operation": "snapshot.create",
                "payload": {"project_id": "demo"},
            })
            self.assertTrue(response["ok"])
            self.assertEqual(response["request_id"], "snapshot-001")
            self.assertEqual(response["result"]["project_id"], "demo")
            self.assertEqual(len(response["result"]["digest"]), 64)
        finally:
            self.server.stop()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.socket_path.exists())

    def test_broker_can_inspect_script_from_bound_snapshot(self):
        snapshot = self.store.create_snapshot("demo")
        thread = self._start()
        try:
            response = self._request({
                "version": 1,
                "request_id": "inspect-script-001",
                "operation": "snapshot.inspect_script",
                "payload": {
                    "project_id": "demo",
                    "snapshot_id": snapshot.snapshot_id,
                    "digest": snapshot.digest,
                    "source_generation": snapshot.source_generation,
                    "script_name": "test",
                },
            })
            self.assertTrue(response["ok"])
            self.assertEqual(response["result"]["script_body"], "echo ok")
            self.assertEqual(response["result"]["digest"], snapshot.digest)
            self.assertEqual(len(response["result"]["package_json_sha256"]), 64)
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_broker_receives_only_record_bound_workspace_descriptor(self):
        snapshot = self.store.create_snapshot("demo")
        thread = self._start()
        try:
            created = self._request({
                "version": 1,
                "request_id": "workspace-create-001",
                "operation": "workspace.create",
                "payload": {
                    "project_id": "demo",
                    "snapshot_id": snapshot.snapshot_id,
                    "digest": snapshot.digest,
                    "source_generation": snapshot.source_generation,
                    "executor_uid": self.executor_uid,
                },
            })
            self.assertTrue(created["ok"])
            workspace_id = created["result"]["workspace_id"]
            request = {
                "version": 1,
                "request_id": "workspace-open-001",
                "operation": "workspace.open",
                "payload": {
                    "workspace_id": workspace_id,
                    "project_id": "demo",
                    "snapshot_id": snapshot.snapshot_id,
                    "digest": snapshot.digest,
                    "source_generation": snapshot.source_generation,
                    "executor_uid": self.executor_uid,
                },
            }
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(str(self.socket_path))
                send_json(client, request)
                response, descriptor = receive_json_with_fd(client)
                try:
                    self.assertTrue(response["ok"])
                    self.assertEqual(response["result"]["workspace_id"], workspace_id)
                    info = os.fstat(descriptor)
                    self.assertEqual(info.st_mode & 0o777, 0o770)
                finally:
                    os.close(descriptor)
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_broker_receives_only_record_bound_workspace_descriptor(self):
        snapshot = self.store.create_snapshot("demo")
        thread = self._start()
        try:
            created = self._request({
                "version": 1,
                "request_id": "workspace-create-001",
                "operation": "workspace.create",
                "payload": {
                    "project_id": "demo",
                    "snapshot_id": snapshot.snapshot_id,
                    "digest": snapshot.digest,
                    "source_generation": snapshot.source_generation,
                    "executor_uid": self.executor_uid,
                },
            })
            self.assertTrue(created["ok"])
            workspace_id = created["result"]["workspace_id"]
            request = {
                "version": 1,
                "request_id": "workspace-open-001",
                "operation": "workspace.open",
                "payload": {
                    "workspace_id": workspace_id,
                    "project_id": "demo",
                    "snapshot_id": snapshot.snapshot_id,
                    "digest": snapshot.digest,
                    "source_generation": snapshot.source_generation,
                    "executor_uid": self.executor_uid,
                },
            }
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(str(self.socket_path))
                send_json(client, request)
                response, descriptor = receive_json_with_fd(client)
                try:
                    self.assertTrue(response["ok"])
                    self.assertEqual(response["result"]["workspace_id"], workspace_id)
                    self.assertEqual(os.fstat(descriptor).st_mode & 0o777, 0o770)
                finally:
                    os.close(descriptor)
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_rejects_project_outside_explicit_allowlist(self):
        thread = self._start()
        try:
            response = self._request({
                "version": 1,
                "request_id": "snapshot-002",
                "operation": "snapshot.create",
                "payload": {"project_id": "not-granted"},
            })
            self.assertFalse(response["ok"])
            self.assertEqual(response["error_code"], "not_authorized")
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_snapshot_request_rejects_executor_peer_identity(self):
        request = ProjectStoreRequest.parse({
            "version": 1,
            "request_id": "snapshot-unauthorized",
            "operation": "snapshot.create",
            "payload": {"project_id": "demo"},
        })
        with self.assertRaises(PermissionError):
            self.server._dispatch(request, self.executor_uid)

    def test_authorized_but_unimplemented_publication_fails_closed(self):
        thread = self._start()
        try:
            with patch(
                "nexbridge_agent.project_store_service.peer_credentials",
                return_value=PeerCredentials(pid=os.getpid(), uid=self.executor_uid, gid=os.getgid()),
            ):
                response = self._request({
                    "version": 1,
                    "request_id": "publication-001",
                    "operation": "publication.publish",
                    "payload": {
                        "workspace_id": "workspace_identifier_123",
                        "project_id": "demo",
                        "snapshot_id": "snapshot_identifier_123",
                        "digest": "a" * 64,
                        "source_generation": "b" * 64,
                    },
                })
            self.assertFalse(response["ok"])
            self.assertEqual(response["error_code"], "operation_unavailable")
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_creates_snapshot_bound_workspace_for_configured_executor(self):
        snapshot = self.store.create_snapshot("demo")
        thread = self._start()
        try:
            response = self._request({
                "version": 1,
                "request_id": "workspace-create-001",
                "operation": "workspace.create",
                "payload": {
                    "project_id": "demo",
                    "snapshot_id": snapshot.snapshot_id,
                    "digest": snapshot.digest,
                    "source_generation": snapshot.source_generation,
                    "executor_uid": self.executor_uid,
                },
            })
            self.assertTrue(response["ok"])
            result = response["result"]
            self.assertEqual(result["project_id"], "demo")
            self.assertEqual(result["snapshot_id"], snapshot.snapshot_id)
            self.assertEqual(result["digest"], snapshot.digest)
            self.assertEqual(result["source_generation"], snapshot.source_generation)
            self.assertEqual(result["executor_uid"], self.executor_uid)
            workspace_id = result["workspace_id"]
            self.assertNotIn("path", result)
            self.assertTrue((self.store.workspaces_root / workspace_id).is_dir())
            record = self.store.workspace_records_root / f"{workspace_id}.json"
            self.assertEqual(record.stat().st_mode & 0o777, 0o400)
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_workspace_create_rejects_unconfigured_executor_uid(self):
        snapshot = self.store.create_snapshot("demo")
        thread = self._start()
        try:
            response = self._request({
                "version": 1,
                "request_id": "workspace-create-wrong-uid",
                "operation": "workspace.create",
                "payload": {
                    "project_id": "demo",
                    "snapshot_id": snapshot.snapshot_id,
                    "digest": snapshot.digest,
                    "source_generation": snapshot.source_generation,
                    "executor_uid": self.executor_uid + 100,
                },
            })
            self.assertFalse(response["ok"])
            self.assertEqual(response["error_code"], "not_authorized")
            self.assertEqual(list(self.store.workspaces_root.iterdir()), [])
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_executor_can_release_its_assigned_workspace(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=self.executor_uid,
        )
        thread = self._start()
        try:
            with patch(
                "nexbridge_agent.project_store_service.peer_credentials",
                return_value=PeerCredentials(pid=os.getpid(), uid=self.executor_uid, gid=os.getgid()),
            ):
                response = self._request({
                    "version": 1,
                    "request_id": "workspace-release-001",
                    "operation": "workspace.release",
                    "payload": {"workspace_id": workspace.workspace_id},
                })
            self.assertTrue(response["ok"])
            self.assertTrue(response["result"]["released"])
            self.assertFalse((self.store.workspaces_root / workspace.workspace_id).exists())
            self.assertFalse((self.store.workspace_records_root / f"{workspace.workspace_id}.json").exists())
        finally:
            self.server.stop()
            thread.join(timeout=2)

    def test_workspace_release_rejects_wrong_executor_identity(self):
        snapshot = self.store.create_snapshot("demo")
        workspace = self.store.create_bound_workspace(
            project_id="demo",
            snapshot_id=snapshot.snapshot_id,
            digest=snapshot.digest,
            source_generation=snapshot.source_generation,
            executor_uid=self.executor_uid,
        )
        with self.assertRaises(PermissionError):
            self.store.release_bound_workspace(
                workspace_id=workspace.workspace_id,
                executor_uid=self.executor_uid + 1,
            )
        self.assertTrue((self.store.workspaces_root / workspace.workspace_id).is_dir())

    def test_socket_path_collision_is_not_unlinked(self):
        self.socket_path.touch()
        with self.assertRaises(FileExistsError):
            self.server._bind()
        self.assertTrue(self.socket_path.is_file())


if __name__ == "__main__":
    unittest.main()
