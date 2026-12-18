from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .approval_protocol import ApprovalRequest, canonical_project_path, command_digest
from .executor_processes import ExecutorProcessTable

_PROCESS_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_MAX_CURSOR = 2**63 - 1


class ExecutorProcessController:
    """Broker-only process lifecycle facade over the executor-local process table.

    Mutating methods require the exact ApprovalRequest whose signed grant was
    consumed by the executor transport. Read operations are non-mutating and
    remain project-bound. Never expose this controller on the Agent socket.
    """

    def __init__(
        self,
        *,
        granted_root: Path,
        process_table: ExecutorProcessTable | None = None,
    ) -> None:
        self.granted_root = Path(granted_root).resolve(strict=True)
        if not self.granted_root.is_dir():
            raise ValueError("Executor grant root must be a directory.")
        self.process_table = process_table or ExecutorProcessTable()

    def _project(self, project_path: str) -> Path:
        if not isinstance(project_path, str) or not project_path:
            raise ValueError("Project path is required.")
        return canonical_project_path(Path(project_path), self.granted_root)

    @staticmethod
    def _require_approval(
        request: ApprovalRequest | None,
        *,
        project: Path,
        operation: str,
        argv: list[str] | None = None,
    ) -> None:
        if request is None:
            raise PermissionError("A consumed owner approval grant is required.")
        if (
            request.project_path != str(project)
            or request.operation != operation
            or (argv is not None and request.command_sha256 != command_digest(argv, project))
        ):
            raise PermissionError("Approval does not match the exact process operation.")

    def start(
        self,
        *,
        project_path: str,
        argv: list[str],
        request: ApprovalRequest | None,
    ) -> dict[str, Any]:
        project = self._project(project_path)
        if request is None or request.operation not in {
            "package_script",
            "command_console",
            "bash_script",
        }:
            raise PermissionError("A consumed process-start approval grant is required.")
        self._require_approval(
            request, project=project, operation=request.operation, argv=argv
        )
        environment = {
            "PATH": os.defpath,
            "HOME": str(project),
            "LANG": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONNOUSERSITE": "1",
        }
        result = self.process_table.start(
            project=project,
            argv=argv,
            environment=environment,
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
    ) -> dict[str, Any]:
        project = self._project(project_path)
        if not isinstance(process_id, str) or not _PROCESS_ID.fullmatch(process_id):
            raise ValueError("Process ID is invalid.")
        # Bind stop approval to the opaque process ID and project. The argv
        # digest is constructed by the broker and must be identical here.
        expected_argv = ["nexbridge-process-stop", process_id]
        self._require_approval(
            request, project=project, operation="stop_process", argv=expected_argv
        )
        return self.process_table.stop(process_id=process_id, project=project)

    def list(self, *, project_path: str) -> list[dict[str, Any]]:
        project = self._project(project_path)
        return self.process_table.list(project=project)

    def shutdown(self) -> None:
        self.process_table.shutdown()
