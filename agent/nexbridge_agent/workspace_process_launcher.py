from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence


def workspace_launcher_argv(workspace_fd: int, argv: Sequence[str]) -> list[str]:
    """Build a shell-free launcher command bound to one inherited workspace FD."""
    if type(workspace_fd) is not int or workspace_fd < 3:
        raise ValueError("Workspace descriptor must be an open non-standard FD.")
    try:
        info = os.fstat(workspace_fd)
    except OSError as exc:
        raise ValueError("Workspace descriptor is not open.") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Workspace descriptor must refer to a directory.")
    if (
        not isinstance(argv, (list, tuple))
        or not argv
        or any(
            not isinstance(part, str) or not part or "\x00" in part
            for part in argv
        )
    ):
        raise ValueError("Workspace command arguments are invalid.")
    return [
        sys.executable,
        "-m",
        "nexbridge_agent.workspace_exec",
        str(workspace_fd),
        "--",
        *argv,
    ]


def start_workspace_process(
    *,
    workspace_fd: int,
    argv: Sequence[str],
    environment: Mapping[str, str],
) -> subprocess.Popen[bytes]:
    """Start a managed child with only the workspace directory FD passed through.

    The child changes directory by descriptor and installs Landlock in
    workspace_exec before replacing itself with the requested executable.
    No project path or parent-process cwd is accepted by this API.
    """
    if not isinstance(environment, Mapping) or any(
        not isinstance(key, str)
        or not key
        or not isinstance(value, str)
        or "\x00" in key
        or "\x00" in value
        for key, value in environment.items()
    ):
        raise ValueError("Workspace process environment is invalid.")
    command = workspace_launcher_argv(workspace_fd, argv)
    child_environment = dict(environment)
    package_root = str(Path(__file__).resolve().parents[1])
    inherited_pythonpath = child_environment.get("PYTHONPATH", "")
    child_environment["PYTHONPATH"] = package_root + (os.pathsep + inherited_pythonpath if inherited_pythonpath else "")
    return subprocess.Popen(
        command,
        env=child_environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        close_fds=True,
        pass_fds=(workspace_fd,),
        start_new_session=True,
        bufsize=0,
    )
