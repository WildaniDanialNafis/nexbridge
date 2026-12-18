from __future__ import annotations
import shlex
from pathlib import Path
from typing import Protocol
from .approval_protocol import ApprovalRequest, HMACGrantAuthority, SignedApprovalGrant

class ApprovalPrompt(Protocol):
    async def approve(self, *, project: str, operation: str, command: str, operator: str | None = None) -> bool: ...

class OwnerApprovalBroker:
    """Owner-session approval core, intended to run outside the relay Agent.

    Signed grants are internal broker-to-executor values. A future IPC adapter
    must forward them directly to the executor, never to Agent or browser.
    """
    def __init__(self, *, granted_root: Path, prompt: ApprovalPrompt, authority: HMACGrantAuthority) -> None:
        self.granted_root, self.prompt, self.authority = Path(granted_root), prompt, authority

    async def approve(self, *, request_id: str, project_name: str, operation: str,
                      argv: list[str], operator_email: str | None = None) -> SignedApprovalGrant:
        if (not isinstance(project_name, str) or not project_name or project_name in {".", ".."}
                or "/" in project_name or "\\" in project_name or "\x00" in project_name):
            raise ValueError("Nama proyek tidak valid.")
        project = self.granted_root / project_name
        request = ApprovalRequest.create(request_id=request_id, project_path=project,
            granted_root=self.granted_root, operation=operation, argv=argv, working_directory=project)
        approved = await self.prompt.approve(project=project.name, operation=operation,
            command=shlex.join(argv), operator=operator_email)
        if not approved:
            raise PermissionError("Persetujuan pemilik ditolak.")
        return self.authority.issue(request)
