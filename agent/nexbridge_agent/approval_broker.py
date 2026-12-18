from __future__ import annotations

import hashlib
import hmac
import json
import re
from pathlib import Path
from typing import Protocol

from .approval_protocol import (
    ApprovalRequest,
    Ed25519GrantAuthority,
    HMACGrantAuthority,
    SignedApprovalGrant,
    command_digest,
)

_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_SCRIPT_NAME = re.compile(r"^[A-Za-z0-9:_-]{1,80}$")
_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
_MAX_MANIFEST_BYTES = 1_048_576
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
    project: Path,
    argv: list[str],
    request: ApprovalRequest,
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

    manifest = project / "package.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise PermissionError("package.json harus berupa file reguler tanpa symlink.")
    if manifest.stat().st_size > _MAX_MANIFEST_BYTES:
        raise ValueError("package.json melebihi batas ukuran persetujuan.")

    manifest_bytes = manifest.read_bytes()
    exact_digest = command_digest(
        argv,
        project,
        operation="package_script",
        _package_manifest_bytes=manifest_bytes,
    )
    if not hmac.compare_digest(exact_digest, request.command_sha256):
        raise PermissionError("package.json berubah saat menyiapkan persetujuan owner.")

    try:
        package = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("package.json bukan UTF-8 JSON yang valid.") from exc
    scripts = package.get("scripts") if isinstance(package, dict) else None
    script_body = scripts.get(argv[2]) if isinstance(scripts, dict) else None
    if not isinstance(script_body, str):
        raise PermissionError("Script yang diminta tidak ada pada package.json yang disetujui.")
    if len(script_body) > _MAX_SCRIPT_BODY_CHARS:
        raise ValueError("Isi package script melebihi batas tampilan persetujuan.")

    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    display_script = json.dumps(script_body, ensure_ascii=True)
    rendered = (
        f"argv: {_safe_argv_display(argv)}\n"
        f"package.json script ({argv[2]}): {display_script}\n"
        f"package.json SHA-256: {manifest_sha256}\n"
        f"project snapshot SHA-256: {request.project_snapshot_sha256}\n"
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
        authority: HMACGrantAuthority | Ed25519GrantAuthority,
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
    ) -> SignedApprovalGrant:
        if operation in {"git_fetch", "git_pull", "git_push"}:
            raise PermissionError(
                "Remote Git is disabled until destination-bound egress and credentials are implemented."
            )
        if operation in {"git_stage", "git_commit", "git_checkout"}:
            raise PermissionError(
                "Git mutations are disabled because each execution uses an ephemeral workspace with no automatic source writeback."
            )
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
        request = ApprovalRequest.create(
            request_id=request_id,
            project_path=project,
            granted_root=self.granted_root,
            operation=operation,
            argv=argv,
            working_directory=project,
        )
        display_command = (
            _package_script_prompt(project, argv, request)
            if operation == "package_script"
            else (
                f"argv: {_safe_argv_display(argv)}\\n"
                + (
                    f"project snapshot SHA-256: {request.project_snapshot_sha256}"
                    if request.project_snapshot_sha256 is not None
                    else "project snapshot SHA-256: not applicable (approved process ID is the target)"
                )
            )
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
