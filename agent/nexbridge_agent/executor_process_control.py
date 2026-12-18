from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .approval_protocol import (
    ApprovalRequest,
    Ed25519GrantAuthority,
    HMACGrantAuthority,
    SignedApprovalGrant,
    canonical_project_path,
    command_digest,
)
from .executor_processes import ExecutorProcessTable
from .project_snapshot import ProjectSnapshotStore
from .landlock_sandbox import launcher_argv, launcher_environment

_PROCESS_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
_SCRIPT_NAME = re.compile(r"^[A-Za-z0-9:_-]{1,80}$")
_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_MAX_CURSOR = 2**63 - 1
_MAX_MANIFEST_BYTES = 1_048_576


class ExecutorProcessController:
    """Executor-local process lifecycle and grant-consumption boundary."""

    def __init__(
        self,
        *,
        granted_root: Path,
        granted_projects: set[str],
        authority: HMACGrantAuthority | Ed25519GrantAuthority,
        process_table: ExecutorProcessTable | None = None,
        snapshot_store: ProjectSnapshotStore | None = None,
    ) -> None:
        root_input = Path(granted_root)
        if root_input.is_symlink():
            raise ValueError("Executor grant root must not be a symlink.")
        self.granted_root = root_input.resolve(strict=True)
        if not self.granted_root.is_dir():
            raise ValueError("Executor grant root must be a directory.")
        if not isinstance(granted_projects, set) or not granted_projects:
            raise ValueError("Executor project allowlist must be explicit and non-empty.")
        if any(
            not isinstance(name, str)
            or not _PROJECT_NAME.fullmatch(name)
            or name in {".", ".."}
            for name in granted_projects
        ):
            raise ValueError("Executor project allowlist contains an invalid name.")
        if not isinstance(authority, (HMACGrantAuthority, Ed25519GrantAuthority)):
            raise ValueError("Executor process controller requires a supported grant authority.")
        self.granted_projects = frozenset(granted_projects)
        self.authority = authority
        self.snapshot_store = snapshot_store or ProjectSnapshotStore(
            snapshot_root=self.granted_root.parent / f".nexbridge-snapshots-{self.granted_root.name}",
            workspace_root=self.granted_root.parent / f".nexbridge-workspaces-{self.granted_root.name}",
        )
        self.process_table = process_table or ExecutorProcessTable(
            cleanup_workspace=self.snapshot_store.cleanup_workspace,
        )
        if process_table is not None:
            self.process_table.cleanup_workspace = self.snapshot_store.cleanup_workspace

    def _project(self, project_path: str) -> Path:
        if not isinstance(project_path, str) or not project_path:
            raise ValueError("Project path is required.")
        project = canonical_project_path(Path(project_path), self.granted_root)
        if project.name not in self.granted_projects:
            raise PermissionError("Project is not explicitly granted to the executor.")
        return project

    def _require_approval(
        self,
        request: ApprovalRequest | None,
        grant: SignedApprovalGrant | None,
        *,
        project: Path,
        operation: str,
        argv: list[str],
    ) -> None:
        if not isinstance(request, ApprovalRequest) or not isinstance(grant, SignedApprovalGrant):
            raise PermissionError("A signed owner approval grant is required.")
        if (
            request.project_path != str(project)
            or request.operation != operation
            or request.command_sha256
            != command_digest(argv, project, operation=operation)
        ):
            raise PermissionError("Approval does not match the exact process operation.")
        if not self.authority.consume(grant, request):
            raise PermissionError("Grant is invalid, expired, mismatched, or already consumed.")

    @staticmethod
    def _validate_package_script(project: Path, argv: list[str]) -> None:
        if (
            not isinstance(argv, list)
            or len(argv) != 3
            or not isinstance(argv[0], str)
            or not Path(argv[0]).is_absolute()
            or Path(argv[0]).name not in _PACKAGE_MANAGERS
            or argv[1] != "run"
            or not isinstance(argv[2], str)
            or not _SCRIPT_NAME.fullmatch(argv[2])
        ):
            raise ValueError("Executor process start accepts only an exact package-manager run script.")
        manifest = project / "package.json"
        if manifest.is_symlink() or not manifest.is_file():
            raise PermissionError("package.json must remain a regular non-symlink file.")
        if manifest.stat().st_size > _MAX_MANIFEST_BYTES:
            raise ValueError("package.json exceeds the executor validation limit.")
        try:
            package = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("package.json is not valid UTF-8 JSON.") from exc
        scripts = package.get("scripts") if isinstance(package, dict) else None
        if not isinstance(scripts, dict) or not isinstance(scripts.get(argv[2]), str):
            raise PermissionError("Requested package script is not present in the granted manifest.")

    def start(
        self,
        *,
        project_path: str,
        argv: list[str],
        request: ApprovalRequest | None,
        grant: SignedApprovalGrant | None,
    ) -> dict[str, Any]:
        project = self._project(project_path)
        self._require_approval(
            request,
            grant,
            project=project,
            operation="package_script",
            argv=argv,
        )
        prepared = self.snapshot_store.prepare(
            project=project,
            expected_sha256=request.project_snapshot_sha256 or "",
        )
        try:
            self._validate_package_script(prepared.workspace_path, argv)
            snapshot_manifest = (prepared.workspace_path / "package.json").read_bytes()
            if command_digest(
                argv,
                project,
                operation="package_script",
                _package_manifest_bytes=snapshot_manifest,
            ) != request.command_sha256:
                raise PermissionError("package.json in the verified snapshot does not match the owner-approved command.")
            executable = Path(argv[0])
            try:
                executable_relative = executable.relative_to(project)
            except ValueError:
                launch_argv = list(argv)
            else:
                mapped_executable = prepared.workspace_path / executable_relative
                if not mapped_executable.is_file():
                    raise PermissionError("Project-local package manager executable is missing from the verified workspace.")
                launch_argv = [str(mapped_executable), *argv[1:]]
            application_root = Path(__file__).resolve().parents[1]
            environment = launcher_environment(prepared.workspace_path, application_root=application_root)
            launch = launcher_argv(
                snapshot_path=prepared.snapshot_path,
                workspace_path=prepared.workspace_path,
                argv=launch_argv,
                python=sys.executable,
                application_root=application_root,
            )
            result = self.process_table.start(
                project=project,
                workspace_id=prepared.workspace_id,
                workspace=prepared.workspace_path,
                snapshot_sha256=prepared.snapshot_sha256,
                argv=launch,
                environment=environment,
                script=argv[2],
                package_manager=Path(argv[0]).name,
            )
        except Exception:
            self.snapshot_store.cleanup_workspace(prepared.workspace_id)
            raise
        return {
            **result,
            "project_path": str(project),
            "workspace_id": prepared.workspace_id,
            "snapshot_sha256": prepared.snapshot_sha256,
        }

    def read(
        self,
        *,
        project_path: str,
        process_id: str,
        after_sequence: int = 0,
    ) -> dict[str, Any]:
        project = self._project(project_path)
        if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
            raise ValueError("Process ID is invalid.")
        if type(after_sequence) is not int or not 0 <= after_sequence <= _MAX_CURSOR:
            raise ValueError("Output cursor is invalid.")
        return self.process_table.read(
            process_id=process_id,
            project=project,
            after_sequence=after_sequence,
        )

    def stop(
        self,
        *,
        project_path: str,
        process_id: str,
        request: ApprovalRequest | None,
        grant: SignedApprovalGrant | None,
    ) -> dict[str, Any]:
        project = self._project(project_path)
        if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
            raise ValueError("Process ID is invalid.")
        expected_argv = ["nexbridge-process-stop", process_id]
        self._require_approval(
            request,
            grant,
            project=project,
            operation="stop_process",
            argv=expected_argv,
        )
        return self.process_table.stop(process_id=process_id, project=project)

    def list(self, *, project_path: str) -> list[dict[str, Any]]:
        project = self._project(project_path)
        return self.process_table.list(project=project)

    def shutdown(self) -> None:
        self.process_table.shutdown()
