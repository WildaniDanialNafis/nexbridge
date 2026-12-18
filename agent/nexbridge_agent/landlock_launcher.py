from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .landlock import LandlockResult, apply_landlock, apply_process_group_seccomp


def _absolute_directory(value: str, label: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise ValueError(f"{label} must be an absolute non-root directory.")
    if path.is_symlink():
        raise PermissionError(f"{label} must not be a symlink.")
    resolved = path.resolve(strict=True)
    if resolved != path or not resolved.is_dir():
        raise PermissionError(f"{label} must be a canonical real directory.")
    return resolved


def _absolute_file(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Runtime file must be an absolute path without traversal components.")
    resolved = path.resolve(strict=True)
    if resolved != path or not resolved.is_file():
        raise PermissionError("Runtime file must be a canonical regular file.")
    return resolved


def launch(
    *,
    snapshot: Path,
    workspace: Path,
    runtime_paths: list[Path],
    runtime_files: list[Path],
    runtime_executables: list[Path],
    argv: list[str],
    require_workspace_owner: bool = True,
) -> LandlockResult:
    if not argv or any(not isinstance(item, str) or not item or "\x00" in item for item in argv):
        raise ValueError("Execution argv is empty or invalid.")
    snapshot_path = _absolute_directory(str(snapshot), "Snapshot")
    workspace_path = _absolute_directory(str(workspace), "Workspace")
    canonical_runtime = [
        _absolute_directory(str(path), "Runtime allowlist entry")
        for path in runtime_paths
    ]
    canonical_runtime_files = [_absolute_file(str(path)) for path in runtime_files]
    canonical_runtime_executables = [_absolute_file(str(path)) for path in runtime_executables]
    os.chdir(workspace_path)
    result = apply_landlock(
        snapshot_path=snapshot_path,
        workspace_path=workspace_path,
        runtime_paths=canonical_runtime,
        runtime_files=canonical_runtime_files,
        runtime_executables=canonical_runtime_executables,
        require_workspace_owner=require_workspace_owner,
    )
    apply_process_group_seccomp()
    os.execvpe(argv[0], argv, os.environ.copy())
    raise RuntimeError("execvpe unexpectedly returned.")


def main() -> None:
    parser = argparse.ArgumentParser(description="NexBridge single-threaded Landlock launcher")
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--runtime", action="append", default=[])
    parser.add_argument("--runtime-file", action="append", default=[])
    parser.add_argument("--runtime-executable", action="append", default=[])
    parser.add_argument("--workspace-owner-any", action="store_true")
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.argv
    if command and command[0] == "--":
        command = command[1:]
    try:
        if not command:
            raise ValueError("Execution command is required.")
        launch(
            snapshot=Path(args.snapshot),
            workspace=Path(args.workspace),
            runtime_paths=[Path(item) for item in args.runtime],
            runtime_files=[Path(item) for item in args.runtime_file],
            runtime_executables=[Path(item) for item in args.runtime_executable],
            argv=command,
            require_workspace_owner=not args.workspace_owner_any,
        )
    except Exception as exc:
        print(
            f"NexBridge isolated launcher refused execution: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(126) from exc


if __name__ == "__main__":
    main()
