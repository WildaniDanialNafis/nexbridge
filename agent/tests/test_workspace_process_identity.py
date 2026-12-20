import unittest
from types import SimpleNamespace

from nexbridge_agent.workspace_process_identity import WorkspaceProcessIdentity


class WorkspaceProcessIdentityTest(unittest.TestCase):
    def setUp(self):
        self.values = {
            "workspace_id": "workspace_identifier_01",
            "project_id": "demo-app",
            "snapshot_id": "snapshot_identifier_01",
            "snapshot_digest": "a" * 64,
            "source_generation": "b" * 64,
        }

    def test_identity_is_path_free_and_serializes_only_opaque_claims(self):
        identity = WorkspaceProcessIdentity(**self.values)
        self.assertEqual(identity.as_dict(), self.values)
        self.assertFalse(hasattr(identity, "project_path"))
        self.assertFalse(hasattr(identity, "cwd"))

    def test_identity_can_be_created_from_bound_workspace(self):
        workspace = SimpleNamespace(
            workspace_id=self.values["workspace_id"],
            project_id=self.values["project_id"],
            snapshot_id=self.values["snapshot_id"],
            digest=self.values["snapshot_digest"],
            source_generation=self.values["source_generation"],
            path="/must/not/be/copied",
        )
        identity = WorkspaceProcessIdentity.from_workspace(workspace)
        self.assertEqual(identity.as_dict(), self.values)
        self.assertFalse(hasattr(identity, "path"))

    def test_rejects_path_like_project_identifiers(self):
        for project_id in ("../outside", "nested/project", r"nested\\project", "."):
            with self.subTest(project_id=project_id):
                with self.assertRaises(ValueError):
                    WorkspaceProcessIdentity(**{**self.values, "project_id": project_id})

    def test_rejects_malformed_opaque_ids_and_digests(self):
        invalid = (
            {"workspace_id": "short"},
            {"snapshot_id": "not valid/id"},
            {"snapshot_digest": "A" * 64},
            {"source_generation": "f" * 63},
        )
        for change in invalid:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    WorkspaceProcessIdentity(**{**self.values, **change})

    def test_rejects_incomplete_bound_workspace(self):
        with self.assertRaises(ValueError):
            WorkspaceProcessIdentity.from_workspace(SimpleNamespace(workspace_id="x"))


if __name__ == "__main__":
    unittest.main()
