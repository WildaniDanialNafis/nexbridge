from __future__ import annotations

import hmac
import json
import re
from pathlib import Path
from typing import Protocol

from .approval_protocol import (
    ApprovalRequest,
    HMACGrantAuthority,
    SignedApprovalGrant,
    WorkspaceApprovalRequest,
    command_digest,
)
from .project_store_client import BoundWorkspace, SnapshotScript

_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_SCRIPT_NAME = re.compile(r"^[A-Za-z0-9:_-]{1,80}$")
_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
_MAX_SCRIPT_BODY_CHARS = 8_000
_MAX_PROMPT_COMMAND_BYTES = 48 * 1024


class ApprovalPrompt(Protocol):
    async def approve(
        self,
        *,
        project: str,
        operation: str,
        command: str,
        operator: str | None = None,
    ) -> bool: ...


def _safe_argv_display(argv: list[str]) -> str:
    rendered = json.dumps(argv, ensure_ascii=True)
    if len(rendered.encode("utf-8")) > _MAX_PROMPT_COMMAND_BYTES:
        raise ValueError("Command terlalu besar untuk ditampilkan dengan aman pada prompt owner.")
    return rendered


def _package_script_prompt(
    argv: list[str],
    request: ApprovalRequest,
    snapshot_script: SnapshotScript,
) -> str:
    if (
        len(argv) != 3
        or not isinstance(argv[0], str)
        or not Path(argv[0]).is_absolute()
        or Path(argv[0]).name not in _PACKAGE_MANAGERS
        or argv[1] != "run"
        or not isinstance(argv[2], str)
        or not _SCRIPT_NAME.fullmatch(argv[2])
    ):
        raise ValueError("Approval package script hanya menerima package-manager run <script>.")
    if (
        not isinstance(snapshot_script, SnapshotScript)
        or snapshot_script.script_name != argv[2]
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", snapshot_script.project_id)
        or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", snapshot_script.snapshot_id)
        or not re.fullmatch(r"[a-f0-9]{64}", snapshot_script.digest)
        or not re.fullmatch(r"[a-f0-9]{64}", snapshot_script.source_generation)
        or not isinstance(snapshot_script.script_body, str)
        or len(snapshot_script.script_body) > _MAX_SCRIPT_BODY_CHARS
        or not isinstance(snapshot_script.package_json_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", snapshot_script.package_json_sha256)
    ):
        raise PermissionError("Snapshot script context tidak valid atau tidak cocok dengan permintaan.")
    exact_digest = command_digest(
        argv,
        Path(request.project_path),
        operation="package_script",
        _package_manifest_sha256=snapshot_script.package_json_sha256,
    )
    if not hmac.compare_digest(exact_digest, request.command_sha256):
        raise PermissionError("Fingerprint approval tidak cocok dengan package.json snapshot.")
    display_script = json.dumps(snapshot_script.script_body, ensure_ascii=True)
    rendered = (
        f"argv: {_safe_argv_display(argv)}\n"
        f"package.json script ({argv[2]}) dari snapshot {snapshot_script.snapshot_id}: {display_script}\n"
        f"snapshot SHA-256: {snapshot_script.digest}\n"
        f"source generation: {snapshot_script.source_generation}\n"
        f"package.json SHA-256: {snapshot_script.package_json_sha256}\n"
        f"approval fingerprint: {request.command_sha256}"
    )
    if len(rendered.encode("utf-8")) > _MAX_PROMPT_COMMAND_BYTES:
        raise ValueError("Detail package script terlalu besar untuk prompt owner.")
    return rendered

class OwnerApprovalBroker:
    """Owner-session approval core; signed grants stay broker-to-executor."""

    def __init__(
        self,
        *,
        granted_root: Path,
        granted_projects: set[str],
        prompt: ApprovalPrompt,
        authority: HMACGrantAuthority,
    ) -> None:
        if not isinstance(granted_projects, set) or not granted_projects:
            raise ValueError("Daftar proyek yang diberikan harus eksplisit dan tidak kosong.")
        if any(
            not isinstance(name, str)
            or not _PROJECT_NAME.fullmatch(name)
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
            or "\x00" in name
            for name in granted_projects
        ):
            raise ValueError("Daftar proyek berisi nama yang tidak valid.")
        self.granted_root = Path(granted_root)
        self.granted_projects = frozenset(granted_projects)
        self.prompt = prompt
        self.authority = authority

    @staticmethod
    def _operator_label(operator_email: str | None) -> str:
        if not isinstance(operator_email, str) or not operator_email:
            return "identitas remote tidak diverifikasi"
        safe = re.sub(r"[^A-Za-z0-9_.@+-]", "?", operator_email[:254])
        return f"{safe} (metadata remote; tidak diverifikasi broker)"

    async def approve(
        self,
        *,
        request_id: str,
        project_name: str,
        operation: str,
        argv: list[str],
        operator_email: str | None = None,
        snapshot_script: SnapshotScript | None = None,
    ) -> SignedApprovalGrant:
        if (
            not isinstance(project_name, str)
            or not _PROJECT_NAME.fullmatch(project_name)
            or project_name in {".", ".."}
            or "/" in project_name
            or "\\" in project_name
            or "\x00" in project_name
        ):
            raise ValueError("Nama proyek tidak valid.")
        if project_name not in self.granted_projects:
            raise PermissionError("Proyek belum diberikan izin eksplisit kepada NexBridge.")

        project = self.granted_root / project_name
        if operation == "package_script":
            if snapshot_script is None or snapshot_script.project_id != project_name:
                raise PermissionError("Package script approval requires a matching immutable Project Store snapshot.")
            package_manifest_sha256 = snapshot_script.package_json_sha256
        else:
            if snapshot_script is not None:
                raise ValueError("Snapshot script context is only valid for package_script.")
            package_manifest_sha256 = None
        request = ApprovalRequest.create(
            request_id=request_id,
            project_path=project,
            granted_root=self.granted_root,
            operation=operation,
            argv=argv,
            working_directory=project,
            package_manifest_sha256=package_manifest_sha256,
            snapshot_id=snapshot_script.snapshot_id if snapshot_script is not None else None,
            snapshot_digest=snapshot_script.digest if snapshot_script is not None else None,
            source_generation=snapshot_script.source_generation if snapshot_script is not None else None,
        )
        display_command = (
            _package_script_prompt(argv, request, snapshot_script)
            if operation == "package_script" and snapshot_script is not None
            else f"argv: {_safe_argv_display(argv)}"
        )
        approved = await self.prompt.approve(
            project=project.name,
            operation=operation,
            command=display_command,
            operator=self._operator_label(operator_email),
        )
        if not approved:
            raise PermissionError("Persetujuan pemilik ditolak.")
        return self.authority.issue(request)

    async def approve_workspace(
        self,
        *,
        request_id: str,
        workspace: BoundWorkspace,
        argv: list[str],
        operator_email: str | None = None,
        snapshot_script: SnapshotScript,
    ) -> SignedApprovalGrant:
        """Approve a package script using only an opaque workspace identity.

        No source path or cwd is included in the request or signed grant.
        """
        if not isinstance(workspace, BoundWorkspace):
            raise ValueError("Bound Project Store workspace identity is required.")
        if not isinstance(snapshot_script, SnapshotScript):
            raise ValueError("Immutable Project Store snapshot script is required.")
        if (
            workspace.project_id not in self.granted_projects
            or snapshot_script.project_id != workspace.project_id
            or snapshot_script.snapshot_id != workspace.snapshot_id
            or snapshot_script.digest != workspace.digest
            or snapshot_script.source_generation != workspace.source_generation
            or snapshot_script.script_name != (argv[2] if isinstance(argv, list) and len(argv) == 3 else None)
        ):
            raise PermissionError("Workspace approval does not match the authorized Project Store snapshot.")
        request = WorkspaceApprovalRequest.create(
            request_id=request_id,
            argv=argv,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            snapshot_digest=workspace.digest,
            source_generation=workspace.source_generation,
            workspace_id=workspace.workspace_id,
            package_manifest_sha256=snapshot_script.package_json_sha256,
        )
        display_script = json.dumps(snapshot_script.script_body, ensure_ascii=True)
        rendered = (
            f"argv: {_safe_argv_display(argv)}\\n"
            f"package.json script ({snapshot_script.script_name}) dari snapshot {workspace.snapshot_id}: {display_script}\\n"
            f"snapshot SHA-256: {workspace.digest}\\n"
            f"source generation: {workspace.source_generation}\\n"
            f"package.json SHA-256: {snapshot_script.package_json_sha256}\\n"
            f"workspace ID: {workspace.workspace_id}\\n"
            "publication: only a completed run publishes workspace changes to the project source; failed or stopped runs are not published and their workspace is retained.\\n"
            f"approval fingerprint: {request.command_sha256}"
        )
        if len(rendered.encode("utf-8")) > _MAX_PROMPT_COMMAND_BYTES:
            raise ValueError("Detail workspace package script terlalu besar untuk prompt owner.")
        approved = await self.prompt.approve(
            project=workspace.project_id,
            operation="package_script",
            command=rendered,
            operator=self._operator_label(operator_email),
        )
        if not approved:
            raise PermissionError("Persetujuan pemilik ditolak.")
        return self.authority.issue(request)



    async def approve_workspace_process_stop(
        self,
        *,
        request_id: str,
        workspace: BoundWorkspace,
        process_id: str,
        operator_email: str | None = None,
    ) -> SignedApprovalGrant:
        """Issue a one-time stop grant bound to one process in one workspace."""
        if not isinstance(workspace, BoundWorkspace):
            raise ValueError("Bound Project Store workspace identity is required.")
        if workspace.project_id not in self.granted_projects:
            raise PermissionError("Workspace project is not authorized for this Broker.")
        request = WorkspaceApprovalRequest.create_process_stop(
            request_id=request_id,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            snapshot_digest=workspace.digest,
            source_generation=workspace.source_generation,
            workspace_id=workspace.workspace_id,
            process_id=process_id,
        )
        rendered = (
            f"Stop managed process: {process_id}\\n"
            f"project ID: {workspace.project_id}\\n"
            f"snapshot ID: {workspace.snapshot_id}\\n"
            f"snapshot SHA-256: {workspace.digest}\\n"
            f"source generation: {workspace.source_generation}\\n"
            f"workspace ID: {workspace.workspace_id}\\n"
            f"approval fingerprint: {request.command_sha256}"
        )
        approved = await self.prompt.approve(
            project=workspace.project_id,
            operation="stop_process",
            command=rendered,
            operator=self._operator_label(operator_email),
        )
        if not approved:
            raise PermissionError("Persetujuan pemilik untuk menghentikan proses ditolak.")
        return self.authority.issue(request)


    async def approve_workspace_git(
        self,
        *,
        request_id: str,
        workspace: BoundWorkspace,
        process_id: str,
        argv: list[str],
        operator_email: str | None = None,
    ) -> SignedApprovalGrant:
        """Approve one exact Git index mutation in a single managed workspace."""
        if not isinstance(workspace, BoundWorkspace) or workspace.project_id not in self.granted_projects:
            raise PermissionError("Git mutation requires an authorized Project Store workspace.")
        request = WorkspaceApprovalRequest.create_git_operation(
            request_id=request_id,
            argv=argv,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            snapshot_digest=workspace.digest,
            source_generation=workspace.source_generation,
            workspace_id=workspace.workspace_id,
            process_id=process_id,
        )
        rendered = (
            f"Approved Git mutation in workspace: {_safe_argv_display(argv)}\n"
            f"project ID: {workspace.project_id}\n"
            f"snapshot ID: {workspace.snapshot_id}\n"
            f"workspace ID: {workspace.workspace_id}\n"
            f"managed process ID: {process_id}\n"
            f"approval fingerprint: {request.command_sha256}"
        )
        approved = await self.prompt.approve(
            project=workspace.project_id,
            operation="git_operation",
            command=rendered,
            operator=self._operator_label(operator_email),
        )
        if not approved:
            raise PermissionError("Persetujuan pemilik untuk Git mutation ditolak.")
        return self.authority.issue(request)
