from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Protocol

from .approval_protocol import ApprovalRequest, HMACGrantAuthority, SignedApprovalGrant


class ApprovalPrompt(Protocol):
    async def approve(
        self,
        *,
        project: str,
        operation: str,
        command: str,
        operator: str | None = None,
    ) -> bool: ...


class OwnerApprovalBroker:
    """Owner-session approval core, intended to run outside the relay Agent.

    Signed grants are internal broker-to-executor values. A future IPC adapter
    must forward them directly to the executor, never to Agent or browser.
    """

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
            or not name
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
    ) -> SignedApprovalGrant:
        if (
            not isinstance(project_name, str)
            or not project_name
            or project_name in {".", ".."}
            or "/" in project_name
            or "\\" in project_name
            or "\x00" in project_name
        ):
            raise ValueError("Nama proyek tidak valid.")
        if project_name not in self.granted_projects:
            raise PermissionError("Proyek belum diberikan izin eksplisit kepada NexBridge.")

        project = self.granted_root / project_name
        request = ApprovalRequest.create(
            request_id=request_id,
            project_path=project,
            granted_root=self.granted_root,
            operation=operation,
            argv=argv,
            working_directory=project,
        )
        approved = await self.prompt.approve(
            project=project.name,
            operation=operation,
            command=shlex.join(argv),
            operator=self._operator_label(operator_email),
        )
        if not approved:
            raise PermissionError("Persetujuan pemilik ditolak.")
        return self.authority.issue(request)
