from __future__ import annotations

import unittest

from nexbridge_agent.project_store_protocol import (
    ProjectStoreRequest,
    authorize_project_store_peer,
)


class ProjectStoreProtocolTest(unittest.TestCase):
    def test_round_trips_snapshot_request(self):
        value = {
            "version": 1,
            "request_id": "snapshot-01",
            "operation": "snapshot.create",
            "payload": {"project_id": "birthday-card"},
        }
        request = ProjectStoreRequest.parse(value)
        self.assertEqual(request.to_payload(), value)

    def test_rejects_unknown_envelope_and_payload_fields(self):
        base = {
            "version": 1,
            "request_id": "snapshot-01",
            "operation": "snapshot.create",
            "payload": {"project_id": "birthday-card"},
        }
        with self.assertRaisesRegex(ValueError, "envelope"):
            ProjectStoreRequest.parse({**base, "debug": True})
        with self.assertRaisesRegex(ValueError, "payload"):
            ProjectStoreRequest.parse({
                **base, "payload": {"project_id": "birthday-card", "path": "/srv/projects/demo"},
            })

    def test_rejects_unsupported_version_and_unknown_operation(self):
        base = {
            "version": 2,
            "request_id": "snapshot-01",
            "operation": "snapshot.create",
            "payload": {"project_id": "birthday-card"},
        }
        with self.assertRaisesRegex(ValueError, "version"):
            ProjectStoreRequest.parse(base)
        with self.assertRaisesRegex(ValueError, "operation"):
            ProjectStoreRequest.parse({**base, "version": 1, "operation": "shell.exec"})

    def test_rejects_path_shaped_or_invalid_identifiers(self):
        base = {
            "version": 1,
            "request_id": "snapshot-01",
            "operation": "snapshot.create",
            "payload": {"project_id": "../private"},
        }
        with self.assertRaisesRegex(ValueError, "project ID"):
            ProjectStoreRequest.parse(base)

    def test_validates_snapshot_and_workspace_binding_fields(self):
        value = {
            "version": 1,
            "request_id": "workspace-01",
            "operation": "workspace.create",
            "payload": {
                "project_id": "demo",
                "snapshot_id": "snapshot_identifier_123",
                "digest": "a" * 64,
                "source_generation": "generation_identifier_123",
                "executor_uid": 993,
            },
        }
        self.assertEqual(ProjectStoreRequest.parse(value).operation, "workspace.create")
        with self.assertRaisesRegex(ValueError, "digest"):
            ProjectStoreRequest.parse({
                **value, "payload": {**value["payload"], "digest": "../bad"},
            })

    def test_validates_snapshot_script_inspection_request(self):
        value = {
            "version": 1,
            "request_id": "inspect-script-01",
            "operation": "snapshot.inspect_script",
            "payload": {
                "project_id": "demo",
                "snapshot_id": "snapshot_identifier_123",
                "digest": "a" * 64,
                "source_generation": "b" * 64,
                "script_name": "build",
            },
        }
        self.assertEqual(ProjectStoreRequest.parse(value).operation, "snapshot.inspect_script")
        with self.assertRaisesRegex(ValueError, "script name"):
            ProjectStoreRequest.parse({
                **value, "payload": {**value["payload"], "script_name": "../build"},
            })

    def test_validates_workspace_open_descriptor_request(self):
        value = {
            "version": 1,
            "request_id": "workspace-open-01",
            "operation": "workspace.open",
            "payload": {
                "workspace_id": "workspace_identifier_123",
                "project_id": "demo",
                "snapshot_id": "snapshot_identifier_123",
                "digest": "a" * 64,
                "source_generation": "b" * 64,
                "executor_uid": 993,
            },
        }
        self.assertEqual(ProjectStoreRequest.parse(value).operation, "workspace.open")
        with self.assertRaisesRegex(ValueError, "workspace ID"):
            ProjectStoreRequest.parse({
                **value, "payload": {**value["payload"], "workspace_id": "../escape"},
            })

    def test_authorizes_only_expected_service_identity_per_operation(self):
        authorize_project_store_peer("snapshot.create", 992, broker_uid=992, executor_uid=993)
        authorize_project_store_peer("snapshot.inspect_script", 992, broker_uid=992, executor_uid=993)
        authorize_project_store_peer("publication.publish", 993, broker_uid=992, executor_uid=993)
        authorize_project_store_peer("publication.status", 992, broker_uid=992, executor_uid=993)
        authorize_project_store_peer("publication.status", 993, broker_uid=992, executor_uid=993)
        with self.assertRaises(PermissionError):
            authorize_project_store_peer("snapshot.create", 993, broker_uid=992, executor_uid=993)
        with self.assertRaises(PermissionError):
            authorize_project_store_peer("publication.publish", 992, broker_uid=992, executor_uid=993)
        with self.assertRaises(PermissionError):
            authorize_project_store_peer("unknown", 992, broker_uid=992, executor_uid=993)

    def test_rejects_invalid_peer_identity_configuration(self):
        with self.assertRaises(ValueError):
            authorize_project_store_peer("snapshot.create", 992, broker_uid=992, executor_uid=992)


if __name__ == "__main__":
    unittest.main()
