from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nexbridge_agent.approval_protocol import Ed25519GrantVerifier
from nexbridge_agent.project_store_client import BoundWorkspace
from nexbridge_agent.workspace_executor_service import WorkspaceExecutorRequestHandler


class _PackageController:
    def __init__(self, authority: Ed25519GrantVerifier) -> None:
        self.executor_uid = 1002
        self.authority = authority
        self.received: dict[str, object] | None = None

    def start(self, **kwargs):
        self.received = kwargs
        return {"ok": True, "process_id": "process-opaque-id"}

    def shutdown(self) -> None:
        pass


class WorkspaceExecutorRequestHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.authority = Ed25519GrantVerifier(bytes(32), "executor-instance-" + "a" * 32)
        self.controller = _PackageController(self.authority)
        self.handler = WorkspaceExecutorRequestHandler(
            broker_uid=1001,
            executor_uid=1002,
            authority=self.authority,
            package_controller=self.controller,  # type: ignore[arg-type]
        )
        self.rpc = {
            "action": "start",
            "request_id": "request-001",
            "operation": "package_script",
            "argv": ["/usr/bin/npm", "run", "build"],
            "workspace_id": "workspace_opaque_001",
            "project_id": "demo",
            "snapshot_id": "snapshot_opaque_001",
            "snapshot_digest": "a" * 64,
            "source_generation": "b" * 64,
            "executor_uid": 1002,
            "package_manifest_sha256": "c" * 64,
        }

    def _handle(self, *, peer_uid: int = 1001, rpc: dict | None = None):
        with (
            patch(
                "nexbridge_agent.workspace_executor_service.peer_credentials",
                return_value=SimpleNamespace(uid=peer_uid),
            ),
            patch(
                "nexbridge_agent.workspace_executor_service.receive_json",
                return_value={"rpc": self.rpc if rpc is None else rpc, "grant": "signed-token"},
            ),
        ):
            return self.handler.handle(object())  # type: ignore[arg-type]

    def test_accepts_path_free_workspace_start_and_passes_bound_identity(self) -> None:
        result = self._handle()
        self.assertTrue(result["ok"])
        assert self.controller.received is not None
        workspace = self.controller.received["workspace"]
        self.assertIsInstance(workspace, BoundWorkspace)
        self.assertEqual(workspace.workspace_id, self.rpc["workspace_id"])
        self.assertEqual(workspace.executor_uid, 1002)
        self.assertEqual(self.controller.received["argv"], self.rpc["argv"])

    def test_rejects_legacy_project_path_or_cwd_fields(self) -> None:
        rpc = dict(self.rpc, project_path="/home/owner/project", cwd="/home/owner/project")
        with self.assertRaises(ValueError):
            self._handle(rpc=rpc)
        self.assertIsNone(self.controller.received)

    def test_rejects_non_broker_peer(self) -> None:
        with self.assertRaises(PermissionError):
            self._handle(peer_uid=1003)
        self.assertIsNone(self.controller.received)

    def test_rejects_workspace_bound_to_another_executor_uid(self) -> None:
        rpc = dict(self.rpc, executor_uid=1003)
        with self.assertRaises(PermissionError):
            self._handle(rpc=rpc)
        self.assertIsNone(self.controller.received)


if __name__ == "__main__":
    unittest.main()
