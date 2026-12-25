from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .approval_protocol import (
    ApprovalRequest,
    HMACGrantAuthority,
    SignedApprovalGrant,
    canonical_project_path,
    command_digest,
)
from .executor_processes import ExecutorProcessTable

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
        authority: HMACGrantAuthority,
        process_table: ExecutorProcessTable | None = None,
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
        if not isinstance(authority, HMACGrantAuthority):
            raise ValueError("Executor process controller requires its grant authority.")
        self.granted_projects = frozenset(granted_projects)
        self.authority = authority
        self.process_table = process_table or ExecutorProcessTable()
        if self.process_table.command_builder is None:
            raise RuntimeError(
                "Executor process controller requires a configured command sandbox."
            )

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
        if (
            request is None
            or request.project_id != project.name
            or not request.snapshot_id
            or not request.snapshot_digest
            or not request.source_generation
        ):
            raise PermissionError("Package script grant is not bound to the requested Project Store snapshot.")
        self._validate_package_script(project, argv)
        if command_digest(argv, project, operation="package_script") != request.command_sha256:
            raise PermissionError("package.json changed before executor process launch.")
        environment = {
            "PATH": os.defpath,
            "HOME": str(project),
            "LANG": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONNOUSERSITE": "1",
        }
        if getattr(self.process_table, "command_builder", None) is not None:
            for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
                value = os.environ.get(name)
                if value:
                    environment[name] = value
        result = self.process_table.start(
            project=project,
            argv=argv,
            environment=environment,
            script=argv[2],
            package_manager=Path(argv[0]).name,
        )
        return {**result, "project_path": str(project)}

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
