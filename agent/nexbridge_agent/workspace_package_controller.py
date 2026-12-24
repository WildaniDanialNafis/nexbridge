from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import shutil
import secrets
import subprocess
import threading
from pathlib import Path
from typing import Any

from .approval_protocol import Ed25519GrantVerifier, SignedApprovalGrant, WorkspaceApprovalRequest
from .project_store_client import BoundWorkspace, ProjectStoreClient
from .workspace_process_identity import WorkspaceProcessIdentity
from .workspace_process_table import WorkspaceProcessTable
from .workspace_process_launcher import workspace_launcher_argv, stop_workspace_scope, verify_workspace_sandbox, _READY

_MAX_PACKAGE_JSON_BYTES = 1_048_576
_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})


class WorkspacePackageScriptController:
    """Path-free package-script execution boundary for the isolated Executor.

    The controller accepts only a Project Store workspace identity and a
    workspace-bound one-time grant. It never accepts a source project path or
    cwd, and it reads package metadata only through the opened workspace FD.
    """

    def __init__(
        self,
        *,
        project_store_client: ProjectStoreClient,
        executor_uid: int,
        authority: Ed25519GrantVerifier,
        process_table: WorkspaceProcessTable | None = None,
    ) -> None:
        if not isinstance(project_store_client, ProjectStoreClient):
            raise ValueError("Authenticated Project Store client is required.")
        if type(executor_uid) is not int or executor_uid <= 0 or executor_uid != os.geteuid():
            raise PermissionError("Configured Executor UID must match the current non-root process identity.")
        if not isinstance(authority, Ed25519GrantVerifier):
            raise ValueError("Executor grant verifier is required.")
        self.project_store_client = project_store_client
        self.executor_uid = executor_uid
        self.authority = authority
        self.process_table = process_table or WorkspaceProcessTable()
        self._sandbox_verified = False
        self._sandbox_verify_lock = threading.Lock()

    def _ensure_workspace_sandbox(self, workspace_fd: int) -> None:
        if self._sandbox_verified:
            return
        with self._sandbox_verify_lock:
            if self._sandbox_verified:
                return
            verify_workspace_sandbox(workspace_fd)
            self._sandbox_verified = True

    @staticmethod
    def _read_workspace_manifest(workspace_fd: int) -> tuple[bytes, dict[str, Any]]:
        flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        descriptor = os.open("package.json", flags, dir_fd=workspace_fd)
        try:
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size > _MAX_PACKAGE_JSON_BYTES
            ):
                raise PermissionError("Workspace package.json must be a bounded regular file with one link.")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(descriptor, min(65_536, _MAX_PACKAGE_JSON_BYTES + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > _MAX_PACKAGE_JSON_BYTES:
                    raise ValueError("Workspace package.json exceeds the validation limit.")
            raw = b"".join(chunks)
        finally:
            os.close(descriptor)
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Workspace package.json must be valid UTF-8 JSON.") from exc
        if not isinstance(manifest, dict) or not isinstance(manifest.get("scripts"), dict):
            raise PermissionError("Workspace package.json does not contain a scripts object.")
        return raw, manifest

    def start(
        self,
        *,
        workspace: BoundWorkspace,
        request: WorkspaceApprovalRequest,
        grant: SignedApprovalGrant,
        argv: list[str],
    ) -> dict[str, object]:
        if not isinstance(workspace, BoundWorkspace):
            raise ValueError("Bound Project Store workspace identity is required.")
        if not isinstance(request, WorkspaceApprovalRequest) or not isinstance(grant, SignedApprovalGrant):
            raise PermissionError("A workspace-bound signed approval grant is required.")
        if (
            workspace.executor_uid != self.executor_uid
            or request.operation != "package_script"
            or request.project_id != workspace.project_id
            or request.snapshot_id != workspace.snapshot_id
            or request.snapshot_digest != workspace.digest
            or request.source_generation != workspace.source_generation
            or request.workspace_id != workspace.workspace_id
        ):
            raise PermissionError("Approval grant does not match the Project Store workspace identity.")
        if (
            not isinstance(argv, list)
            or len(argv) != 3
            or not isinstance(argv[0], str)
            or not Path(argv[0]).is_absolute()
            or Path(argv[0]).name not in _PACKAGE_MANAGERS
            or argv[1] != "run"
            or not isinstance(argv[2], str)
            or not re.fullmatch(r"[A-Za-z0-9:_-]{1,80}", argv[2])
        ):
            raise ValueError("Only an exact package-manager run script is accepted.")

        workspace_fd = self.project_store_client.open_workspace(workspace)
        try:
            metadata = os.fstat(workspace_fd)
            if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != self.project_store_client.expected_uid:
                raise PermissionError("Project Store returned a workspace descriptor not owned by the authenticated Project Store service.")
            raw_manifest, manifest = self._read_workspace_manifest(workspace_fd)
            script_name = argv[2]
            scripts = manifest["scripts"]
            if (
                not isinstance(script_name, str)
                or not script_name
                or len(script_name) > 80
                or not isinstance(scripts.get(script_name), str)
            ):
                raise PermissionError("Requested package script is absent from the approved workspace snapshot.")
            # Verify the real system-manager policy before consuming the one-time grant.
            self._ensure_workspace_sandbox(workspace_fd)
            expected = WorkspaceApprovalRequest.create(
                request_id=request.request_id,
                argv=argv,
                project_id=workspace.project_id,
                snapshot_id=workspace.snapshot_id,
                snapshot_digest=workspace.digest,
                source_generation=workspace.source_generation,
                workspace_id=workspace.workspace_id,
                package_manifest_sha256=hashlib.sha256(raw_manifest).hexdigest(),
            )
            if expected != request:
                raise PermissionError("Workspace package manifest or command differs from the approved grant.")
            if not self.authority.consume(grant, request):
                raise PermissionError("Workspace grant is invalid, expired, mismatched, or already consumed.")
            identity = WorkspaceProcessIdentity.from_workspace(workspace)
            environment = {
                "PATH": os.defpath,
                "HOME": ".",
                "LANG": "C.UTF-8",
                "GIT_TERMINAL_PROMPT": "0",
                "PYTHONNOUSERSITE": "1",
                "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            }
            try:
                return self.process_table.start(
                    identity=identity,
                    workspace_fd=workspace_fd,
                    argv=argv,
                    environment=environment,
                    script=script_name,
                    package_manager=Path(argv[0]).name,
                )
            except Exception as start_error:
                try:
                    scope_unverified = self.process_table.has_unverified_scope(identity=identity)
                except Exception as cleanup_check_error:
                    raise RuntimeError(
                        "Executor failed to start and could not verify that its workspace scope is empty; workspace retained."
                    ) from cleanup_check_error
                if scope_unverified:
                    raise RuntimeError(
                        "Executor failed to start while its systemd scope cleanup remained unverified; workspace retained."
                    ) from start_error
                try:
                    self.project_store_client.release_workspace(workspace_id=workspace.workspace_id)
                except Exception as cleanup_error:
                    raise RuntimeError("Executor failed to start and Project Store workspace cleanup also failed.") from cleanup_error
                raise start_error
        finally:
            os.close(workspace_fd)

    def _verified_identity(self, workspace: BoundWorkspace) -> WorkspaceProcessIdentity:
        if not isinstance(workspace, BoundWorkspace) or workspace.executor_uid != self.executor_uid:
            raise PermissionError("Workspace is not bound to this Executor identity.")
        descriptor = self.project_store_client.open_workspace(workspace)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != self.project_store_client.expected_uid:
                raise PermissionError("Project Store returned a workspace descriptor with invalid ownership.")
            return WorkspaceProcessIdentity.from_workspace(workspace)
        finally:
            os.close(descriptor)

    @staticmethod
    def _publication_transaction_id(workspace_id: str, process_id: str) -> str:
        return hashlib.sha256(f"{workspace_id}:{process_id}".encode("utf-8")).hexdigest()[:32]

    def _publish_terminal(
        self,
        *,
        workspace: BoundWorkspace,
        process_id: str,
        result: dict[str, object],
        identity: WorkspaceProcessIdentity | None = None,
    ) -> dict[str, object]:
        execution_status = result.get("status")
        if execution_status in {"failed", "stopped"}:
            enriched = dict(result)
            enriched["execution_status"] = execution_status
            enriched["publication_status"] = "not_published"
            enriched["workspace_retained"] = True
            return enriched
        if execution_status != "completed":
            enriched = dict(result)
            enriched["execution_status"] = execution_status
            enriched["publication_status"] = "pending"
            return enriched
        transaction_id = self._publication_transaction_id(workspace.workspace_id, process_id)
        existing = self.project_store_client.publication_status(transaction_id=transaction_id)
        if existing.get("publication_status") in {"published", "committed", "conflict"}:
            enriched = dict(result)
            enriched["execution_status"] = execution_status
            enriched["publication_status"] = (
                "published" if existing["publication_status"] == "committed"
                else existing["publication_status"]
            )
            enriched["publication_transaction_id"] = transaction_id
            return enriched
        verified_identity = identity or self._verified_identity(workspace)
        if verified_identity != WorkspaceProcessIdentity.from_workspace(workspace):
            raise PermissionError("Git or publication process identity is not bound to this workspace.")
        publication = self.project_store_client.publish_workspace(
            workspace_id=workspace.workspace_id,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            digest=workspace.digest,
            source_generation=workspace.source_generation,
            process_id=process_id,
            execution_status=str(execution_status),
            transaction_id=transaction_id,
        )
        enriched = dict(result)
        enriched["execution_status"] = execution_status
        enriched["publication_status"] = publication.get("publication_status")
        enriched["publication_transaction_id"] = transaction_id
        return enriched

    def read_process(
        self, *, workspace: BoundWorkspace, process_id: str, after_sequence: int = 0
    ) -> dict[str, object]:
        identity = self._verified_identity(workspace)
        if not isinstance(process_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", process_id):
            raise ValueError("Workspace process ID is invalid.")
        result = self.process_table.read(
            process_id=process_id, identity=identity, after_sequence=after_sequence
        )
        if result.get("status") in {"completed", "failed", "stopped"}:
            return self._publish_terminal(workspace=workspace, process_id=process_id, result=result, identity=identity)
        self._verified_identity(workspace)
        enriched = dict(result)
        enriched["execution_status"] = result.get("status")
        enriched["publication_status"] = "pending"
        return enriched

    def list_processes(self, *, workspace: BoundWorkspace) -> list[dict[str, object]]:
        identity = self._verified_identity(workspace)
        return self.process_table.list(identity=identity)

    def stop_process(
        self, *, workspace: BoundWorkspace, process_id: str,
        request: WorkspaceApprovalRequest, grant: SignedApprovalGrant,
    ) -> dict[str, object]:
        if not isinstance(request, WorkspaceApprovalRequest) or not isinstance(grant, SignedApprovalGrant):
            raise PermissionError("Workspace process-stop approval grant is required.")
        identity = self._verified_identity(workspace)
        expected = WorkspaceApprovalRequest.create_process_stop(
            request_id=request.request_id,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            snapshot_digest=workspace.digest,
            source_generation=workspace.source_generation,
            workspace_id=workspace.workspace_id,
            process_id=process_id,
        )
        if request != expected:
            raise PermissionError("Process-stop grant does not match the exact workspace and process.")
        if not self.authority.consume(grant, request):
            raise PermissionError("Process-stop grant is invalid, expired, mismatched, or already consumed.")
        result = self.process_table.stop(process_id=process_id, identity=identity)
        return self._publish_terminal(workspace=workspace, process_id=process_id, result=result, identity=identity)


    def _run_workspace_git(
        self,
        *,
        workspace: BoundWorkspace,
        process_id: str,
        argv: list[str],
    ) -> dict[str, object]:
        identity = self._verified_identity(workspace)
        self.process_table.read(process_id=process_id, identity=identity, after_sequence=0)
        git_path = shutil.which("git")
        if not isinstance(git_path, str) or not Path(git_path).is_absolute():
            raise RuntimeError("Git executable is not available to the isolated Executor.")
        workspace_fd = self.project_store_client.open_workspace(workspace)
        try:
            info = os.fstat(workspace_fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != self.project_store_client.expected_uid:
                raise PermissionError("Project Store returned an untrusted Git workspace descriptor.")
            self._ensure_workspace_sandbox(workspace_fd)
            scope_process_id = secrets.token_urlsafe(18)
            command = workspace_launcher_argv(
                workspace_fd, [git_path, *argv], process_id=scope_process_id
            )
            environment = {
                "PATH": os.defpath,
                "HOME": ".",
                "LANG": "C.UTF-8",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_OPTIONAL_LOCKS": "0",
                "PYTHONNOUSERSITE": "1",
                "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            }
            try:
                completed = subprocess.run(
                    command,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    close_fds=True,
                    timeout=20,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                try:
                    stop_workspace_scope(
                        workspace_fd,
                        process_id=scope_process_id,
                        grace_seconds=0,
                    )
                except RuntimeError as cleanup_error:
                    raise RuntimeError(
                        "Workspace Git timed out and its systemd scope cleanup was not verified."
                    ) from cleanup_error
                raise TimeoutError("Workspace Git operation exceeded its execution deadline.") from exc
            stop_workspace_scope(
                workspace_fd,
                process_id=scope_process_id,
                grace_seconds=0,
            )
            raw_output = completed.stdout
            if raw_output.startswith(_READY):
                raw_output = raw_output[len(_READY):]
            output = raw_output[:48 * 1024].decode("utf-8", errors="replace")
            if len(raw_output) > 48 * 1024:
                output += "\n… [Git output truncated]"
            return {
                "process_id": process_id,
                "exit_code": completed.returncode,
                "status": "completed" if completed.returncode == 0 else "failed",
                "output": output,
            }
        finally:
            os.close(workspace_fd)

    def git_status(self, *, workspace: BoundWorkspace, process_id: str) -> dict[str, object]:
        if not isinstance(process_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", process_id):
            raise ValueError("Workspace process ID is invalid.")
        return self._run_workspace_git(
            workspace=workspace,
            process_id=process_id,
            argv=["status", "--short", "--branch"],
        )

    def git_mutation(
        self,
        *,
        workspace: BoundWorkspace,
        process_id: str,
        argv: list[str],
        request: WorkspaceApprovalRequest,
        grant: SignedApprovalGrant,
    ) -> dict[str, object]:
        if not isinstance(request, WorkspaceApprovalRequest) or not isinstance(grant, SignedApprovalGrant):
            raise PermissionError("Git mutation requires an exact workspace-bound signed grant.")
        expected = WorkspaceApprovalRequest.create_git_operation(
            request_id=request.request_id,
            argv=argv,
            project_id=workspace.project_id,
            snapshot_id=workspace.snapshot_id,
            snapshot_digest=workspace.digest,
            source_generation=workspace.source_generation,
            workspace_id=workspace.workspace_id,
            process_id=process_id,
        )
        if request != expected or request.operation != "git_operation":
            raise PermissionError("Git mutation grant does not match the exact workspace and argv.")
        # A failed sandbox preflight must not consume a valid one-time grant.
        preflight_fd = self.project_store_client.open_workspace(workspace)
        try:
            preflight_info = os.fstat(preflight_fd)
            if not stat.S_ISDIR(preflight_info.st_mode) or preflight_info.st_uid != self.project_store_client.expected_uid:
                raise PermissionError("Project Store returned an untrusted Git preflight descriptor.")
            self._ensure_workspace_sandbox(preflight_fd)
        finally:
            os.close(preflight_fd)
        if not self.authority.consume(grant, request):
            raise PermissionError("Git mutation grant is invalid, expired, mismatched, or already consumed.")
        return self._run_workspace_git(
            workspace=workspace,
            process_id=process_id,
            argv=argv[1:],
        )

    def shutdown(self) -> None:
        self.process_table.shutdown()
