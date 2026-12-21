from __future__ import annotations

import re
from dataclasses import dataclass

_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


@dataclass(frozen=True, slots=True)
class WorkspaceProcessIdentity:
    """Path-free ownership identity for one Executor workspace.

    This value deliberately contains no filesystem path, cwd, or display name.
    It is suitable for process ownership and history keys; it does not itself
    authorize access. Callers must still validate a signed grant and the
    authenticated Project Store workspace record.
    """

    workspace_id: str
    project_id: str
    snapshot_id: str
    snapshot_digest: str
    source_generation: str

    def __post_init__(self) -> None:
        for value, label in (
            (self.workspace_id, "workspace_id"),
            (self.snapshot_id, "snapshot_id"),
        ):
            if not isinstance(value, str) or not _OPAQUE_ID.fullmatch(value):
                raise ValueError(f"{label} must be a valid opaque identifier.")
        if (
            not isinstance(self.project_id, str)
            or not self.project_id
            or len(self.project_id) > 64
            or self.project_id in {".", ".."}
            or not re.fullmatch(r"[A-Za-z0-9._-]+", self.project_id)
            or "/" in self.project_id
            or "\\" in self.project_id
            or "\x00" in self.project_id
        ):
            raise ValueError("project_id must be a non-path project identifier.")
        for value, label in (
            (self.snapshot_digest, "snapshot_digest"),
            (self.source_generation, "source_generation"),
        ):
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise ValueError(f"{label} must be a lowercase SHA-256 digest.")

    @classmethod
    def from_workspace(cls, workspace: object) -> "WorkspaceProcessIdentity":
        """Build identity from ProjectStoreClient.BoundWorkspace without paths."""
        fields = (
            "workspace_id",
            "project_id",
            "snapshot_id",
            "digest",
            "source_generation",
        )
        values = {name: getattr(workspace, name, None) for name in fields}
        if any(value is None for value in values.values()):
            raise ValueError("Bound workspace is missing identity fields.")
        return cls(
            workspace_id=values["workspace_id"],
            project_id=values["project_id"],
            snapshot_id=values["snapshot_id"],
            snapshot_digest=values["digest"],
            source_generation=values["source_generation"],
        )

    def as_dict(self) -> dict[str, str]:
        return {
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "snapshot_id": self.snapshot_id,
            "snapshot_digest": self.snapshot_digest,
            "source_generation": self.source_generation,
        }
