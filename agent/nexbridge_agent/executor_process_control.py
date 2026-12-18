from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import tempfile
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
from .project_snapshot import copy_project_snapshot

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
        snapshot_store: Path,
        workspace_store: Path,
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
        if not isinstance(authority, (HMACGrantAuthority, Ed25519GrantAuthority)):
            raise ValueError("Executor process controller requires a supported grant authority.")
        self.granted_projects = frozenset(granted_projects)
        self.authority = authority
        self.snapshot_store = self._private_store(snapshot_store, "snapshot")
        self.workspace_store = self._private_store(workspace_store, "workspace")
        if self.snapshot_store == self.workspace_store:
            raise ValueError("Snapshot and workspace stores must be separate directories.")
        if (
            self.snapshot_store in self.workspace_store.parents
            or self.workspace_store in self.snapshot_store.parents
        ):
            raise ValueError("Snapshot and workspace stores must not overlap.")
        self.process_table = process_table or ExecutorProcessTable()

    @staticmethod
    def _make_workspace_writable(workspace: Path) -> None:
        for directory, child_directories, files in os.walk(workspace, followlinks=False):
            current = Path(directory)
            if current.is_symlink():
                raise PermissionError("Workspace contains an unexpected symbolic link.")
            os.chmod(current, stat.S_IMODE(current.stat().st_mode) | stat.S_IWUSR | stat.S_IXUSR)
            for name in child_directories + files:
                entry = current / name
                info = entry.lstat()
                if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    raise PermissionError("Workspace contains a symbolic link or special file.")
                mode = stat.S_IMODE(info.st_mode) | stat.S_IWUSR
                if stat.S_ISDIR(info.st_mode):
                    mode |= stat.S_IXUSR
                os.chmod(entry, mode)

    @staticmethod
    def _private_store(path: Path, label: str) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute() or ".." in candidate.parts or candidate.is_symlink():
            raise ValueError(f"Executor {label} store must be an absolute non-symlink path.")
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
        if (
            resolved != candidate
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise PermissionError(f"Executor {label} store must be a real directory owned by the Executor UID with mode 0700.")
        return resolved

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

    def prepare_one_shot(
        self,
        *,
        project_path: str,
        argv: list[str],
    ) -> tuple[Path, list[str], Path]:
        project = self._project(project_path)
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(item, str) or not item or "\\x00" in item for item in argv)
            or not Path(argv[0]).is_absolute()
        ):
            raise ValueError("One-shot execution argv must contain an absolute executable path.")
        executable = Path(argv[0]).resolve(strict=True)
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise PermissionError("One-shot executable is not a regular executable file.")
        runtime_candidates = {
            Path("/usr"),
            Path("/lib"),
            Path("/lib64"),
            Path("/etc/ssl/certs"),
            Path(sys.prefix),
            Path(sys.base_prefix),
        }
        runtime_paths = sorted(
            {
                path.resolve(strict=True)
                for path in runtime_candidates
                if path.exists()
            },
            key=lambda item: (len(item.parts), str(item)),
        )
        runtime_file_candidates = (
            Path("/etc/ld.so.cache"),
            Path("/etc/nsswitch.conf"),
            Path("/etc/passwd"),
            Path("/etc/group"),
            Path("/etc/hosts"),
            Path("/etc/resolv.conf"),
            Path("/etc/gai.conf"),
            Path("/etc/hostname"),
            Path("/etc/localtime"),
        )
        runtime_files = sorted(
            {
                path.resolve(strict=True)
                for path in runtime_file_candidates
                if path.exists() and path.is_file()
            },
            key=str,
        )
        runtime_executables = [executable]
        snapshot = Path(tempfile.mkdtemp(prefix=".one-shot-", dir=self.snapshot_store))
        launcher_argv = [
            sys.executable,
            "-m",
            "nexbridge_agent.landlock_launcher",
            "--snapshot",
            str(snapshot),
            "--workspace",
            str(project),
        ]
        for runtime_path in runtime_paths:
            launcher_argv.extend(["--runtime", str(runtime_path)])
        for runtime_file in runtime_files:
            launcher_argv.extend(["--runtime-file", str(runtime_file)])
        for runtime_executable in runtime_executables:
            launcher_argv.extend(["--runtime-executable", str(runtime_executable)])
        launcher_argv.extend(["--workspace-owner-any", "--", *argv])
        return snapshot, launcher_argv, Path(__file__).resolve().parent.parent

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
        self._validate_package_script(project, argv)
        snapshot = copy_project_snapshot(project, self.snapshot_store)
        if snapshot.path is None:
            raise RuntimeError("Executor snapshot publisher returned no content-addressed path.")
        manifest_path = snapshot.path / "package.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise PermissionError("Published snapshot package.json is not a regular file.")
        manifest_bytes = manifest_path.read_bytes()
        if command_digest(
            argv,
            project,
            operation="package_script",
            _package_manifest_bytes=manifest_bytes,
        ) != request.command_sha256:
            raise PermissionError("Published snapshot package.json does not match the owner-approved manifest.")
        self._validate_package_script(snapshot.path, argv)

        workspace = self.workspace_store / f"workspace-{os.urandom(16).hex()}"
        if workspace.exists() or workspace.is_symlink():
            raise FileExistsError("Executor workspace identifier collision.")
        try:
            shutil.copytree(snapshot.path, workspace, copy_function=shutil.copyfile)
            self._make_workspace_writable(workspace)
            temporary = workspace / ".nexbridge-tmp"
            cache = workspace / ".nexbridge-cache"
            temporary.mkdir(mode=0o700)
            cache.mkdir(mode=0o700)

            package_manager_path = Path(argv[0]).resolve(strict=True)
            if not package_manager_path.is_file() or not os.access(package_manager_path, os.X_OK):
                raise PermissionError("Configured package manager executable is not a regular executable file.")
            runtime_candidates = {
                Path("/usr"),
                Path("/lib"),
                Path("/lib64"),
                Path("/etc/ssl/certs"),
                Path(sys.prefix),
                Path(sys.base_prefix),
            }
            runtime_paths = sorted(
                {
                    path.resolve(strict=True)
                    for path in runtime_candidates
                    if path.exists()
                },
                key=lambda item: (len(item.parts), str(item)),
            )
            runtime_file_candidates = (
                Path("/etc/ld.so.cache"),
                Path("/etc/nsswitch.conf"),
                Path("/etc/passwd"),
                Path("/etc/group"),
                Path("/etc/hosts"),
                Path("/etc/resolv.conf"),
                Path("/etc/gai.conf"),
                Path("/etc/hostname"),
                Path("/etc/localtime"),
            )
            runtime_files = sorted(
                {
                    path.resolve(strict=True)
                    for path in runtime_file_candidates
                    if path.exists() and path.is_file()
                },
                key=str,
            )
            runtime_executables = [package_manager_path]
            launcher_argv = [
                sys.executable,
                "-m",
                "nexbridge_agent.landlock_launcher",
                "--snapshot",
                str(snapshot.path),
                "--workspace",
                str(workspace),
            ]
            for runtime_path in runtime_paths:
                launcher_argv.extend(["--runtime", str(runtime_path)])
            for runtime_file in runtime_files:
                launcher_argv.extend(["--runtime-file", str(runtime_file)])
            for runtime_executable in runtime_executables:
                launcher_argv.extend(["--runtime-executable", str(runtime_executable)])
            launcher_argv.extend(["--", *argv])
            environment = {
                "PATH": os.defpath,
                "HOME": str(workspace),
                "TMPDIR": str(temporary),
                "TMP": str(temporary),
                "TEMP": str(temporary),
                "XDG_CACHE_HOME": str(cache),
                "npm_config_cache": str(cache / "npm"),
                "NEXBRIDGE_SNAPSHOT_PATH": str(snapshot.path),
                "NEXBRIDGE_SNAPSHOT_SHA256": snapshot.sha256,
                "LANG": "C.UTF-8",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "PYTHONNOUSERSITE": "1",
            }
            result = self.process_table.start(
                project=project,
                argv=argv,
                environment=environment,
                script=argv[2],
                package_manager=Path(argv[0]).name,
                working_directory=workspace,
                launcher_argv=launcher_argv,
                launcher_cwd=Path(__file__).resolve().parent.parent,
                cleanup_path=workspace,
            )
        except Exception:
            if workspace.exists() and not workspace.is_symlink():
                shutil.rmtree(workspace)
            raise
        return {
            **result,
            "project_path": str(project),
            "snapshot_sha256": snapshot.sha256,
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
