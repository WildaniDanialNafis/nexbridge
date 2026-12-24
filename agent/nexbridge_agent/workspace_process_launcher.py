from __future__ import annotations

import os
import select
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Mapping, Sequence

_SUDO = "/usr/bin/sudo"
_HELPER = "/usr/local/libexec/nexbridge-executor-sandbox"
_SYSTEMD_RUN = "/usr/bin/systemd-run"
_READY = b"NEXBRIDGE_WORKSPACE_FD_PINNED\n"
_UNIT_PREFIX = "nexbridge-workspace-"

_STARTUP_ACK_TIMEOUT_SECONDS = 10.0
_SCOPE_STOP_TIMEOUT_SECONDS = 45.0
_MAX_STARTUP_ACK_BYTES = 256


def _read_startup_acknowledgement(stream, *, timeout_seconds: float) -> bytes:
    """Read a bounded startup acknowledgement."""
    deadline = time.monotonic() + timeout_seconds
    acknowledgement = bytearray()

    while len(acknowledgement) < _MAX_STARTUP_ACK_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Workspace startup acknowledgement timed out.")

        readable, _, _ = select.select([stream], [], [], remaining)
        if not readable:
            raise TimeoutError("Workspace startup acknowledgement timed out.")

        chunk = os.read(stream.fileno(), 1)
        if not chunk:
            return bytes(acknowledgement)

        acknowledgement.extend(chunk)
        if chunk == b"\n":
            return bytes(acknowledgement)

    raise RuntimeError("Workspace startup acknowledgement exceeded its size limit.")


def validate_workspace_sandbox_helper() -> None:
    """Fail startup if the fixed helper can safely cross into the host system manager."""
    import stat

    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
        uid_map = Path("/proc/self/uid_map").read_text(encoding="ascii").splitlines()
    except OSError as exc:
        raise RuntimeError("Executor host identity namespace cannot be verified.") from exc
    no_new_privileges = next(
        (line.split(":", 1)[1].strip() for line in status.splitlines() if line.startswith("NoNewPrivs:")),
        None,
    )
    if no_new_privileges != "0":
        raise PermissionError("Executor service must not inherit NoNewPrivileges; the child system-manager scope applies it.")
    try:
        mappings = [tuple(int(field) for field in line.split()) for line in uid_map]
    except ValueError as exc:
        raise PermissionError("Executor UID namespace map is malformed.") from exc
    if mappings != [(0, 0, 4294967295)]:
        raise PermissionError("Executor service must run in the host user namespace so sudo can enter the system manager.")

    def trusted_executable(raw_path: str, label: str):
        path = Path(raw_path)
        if not path.is_absolute():
            raise PermissionError(f"{label} must use an absolute path.")
        current = path
        checked_parents: list[Path] = []
        for _ in range(16):
            try:
                link_info = current.lstat()
            except OSError as exc:
                raise RuntimeError(f"{label} is not installed.") from exc
            parent = current.parent.resolve(strict=True)
            checked_parents.append(parent)
            if stat.S_ISLNK(link_info.st_mode):
                if link_info.st_uid != 0:
                    raise PermissionError(f"{label} symlink must be root-owned.")
                target = Path(os.readlink(current))
                current = target if target.is_absolute() else current.parent / target
                continue
            resolved = current.resolve(strict=True)
            info = resolved.stat()
            break
        else:
            raise PermissionError(f"{label} has an excessive or cyclic symlink chain.")

        # Every directory used to reach the executable must be root-owned and
        # non-writable by group/other. This permits distro-managed alternatives
        # (for example /usr/bin/sudo -> /etc/alternatives/sudo) without trusting
        # a replaceable link or directory.
        for parent in checked_parents:
            for directory in (parent, *parent.parents):
                directory_info = directory.stat()
                if (
                    not stat.S_ISDIR(directory_info.st_mode)
                    or directory_info.st_uid != 0
                    or directory_info.st_mode & 0o022
                ):
                    raise PermissionError(f"{label} path contains an untrusted parent directory.")
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or not os.access(resolved, os.X_OK)
        ):
            raise PermissionError(f"{label} must resolve to a root-owned, non-writable executable.")
        if label == "sudo" and not info.st_mode & stat.S_ISUID:
            raise PermissionError("sudo must retain its root-owned setuid bit for the fixed helper policy.")
        return resolved

    for raw_path, label in ((_SUDO, "sudo"), (_SYSTEMD_RUN, "systemd-run"), (_HELPER, "Executor sandbox helper")):
        trusted_executable(raw_path, label)
    try:
        permission = subprocess.run(
            [_SUDO, "-n", "-l", _HELPER],
            env={"PATH": os.defpath},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Executor sudo policy could not be checked.") from exc
    if permission.returncode != 0:
        detail = permission.stderr.decode("utf-8", errors="replace")[-800:].strip()
        raise PermissionError(
            "Executor sudo policy does not authorize the fixed sandbox helper."
            + (f" {detail}" if detail else "")
        )



def workspace_unit_name(process_id: str) -> str:
    if not isinstance(process_id, str) or not process_id or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for ch in process_id):
        raise ValueError("Workspace process identity is invalid.")
    return _UNIT_PREFIX + process_id + ".service"


def _helper_prefix(workspace_fd: int, *, mode: str, process_id: str | None = None) -> list[str]:
    if type(workspace_fd) is not int or workspace_fd < 3:
        raise ValueError("Workspace descriptor must be an open non-standard FD.")
    try:
        info = os.fstat(workspace_fd)
    except OSError as exc:
        raise ValueError("Workspace descriptor is not open.") from exc
    if not os.path.isdir(f"/proc/self/fd/{workspace_fd}") or not __import__("stat").S_ISDIR(info.st_mode):
        raise ValueError("Workspace descriptor must refer to a directory.")
    if process_id is None:
        process_id = secrets.token_urlsafe(18)
    if (
        not isinstance(process_id, str)
        or not 16 <= len(process_id) <= 64
        or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for ch in process_id)
    ):
        raise ValueError("Workspace process identity is invalid.")
    python = str(Path(sys.executable).resolve(strict=True))
    package_root = str(Path(__file__).resolve().parents[1])
    command = [
        _SUDO, "-n", _HELPER, mode,
        "--workspace-pid", str(os.getpid()),
        "--workspace-fd", str(workspace_fd),
        "--python", python,
        "--pythonpath", package_root,
    ]
    if process_id is not None:
        command.extend(("--process-id", process_id))
    return command


def workspace_launcher_argv(workspace_fd: int, argv: Sequence[str], *, process_id: str | None = None) -> list[str]:
    """Build a shell-free system-manager launch bound to one Project Store FD."""
    if (
        not isinstance(argv, (list, tuple))
        or not argv
        or any(not isinstance(part, str) or not part or "\x00" in part for part in argv)
    ):
        raise ValueError("Workspace command arguments are invalid.")
    return [*_helper_prefix(workspace_fd, mode="--workspace", process_id=process_id), "--", *argv]


def verify_workspace_sandbox(workspace_fd: int, *, process_id: str | None = None, timeout_seconds: int = 50) -> None:
    """Run the fixed root-helper preflight before the first approved command can execute."""
    command = _helper_prefix(workspace_fd, mode="--verify", process_id=process_id)
    try:
        result = subprocess.run(
            command,
            env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("System-manager workspace sandbox preflight could not run.") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace")[-1200:].strip()
        raise RuntimeError(
            "System-manager workspace sandbox is unavailable or rejected its policy."
            + (f" {detail}" if detail else "")
        )


def reconcile_workspace_scopes() -> None:
    """Stop and verify every root-registered scope owned by this Executor before service recovery."""
    try:
        result = subprocess.run(
            [_SUDO, "-n", _HELPER, "--reconcile"],
            env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=420.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Orphaned workspace scopes could not be reconciled.") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace")[-1200:].strip()
        raise RuntimeError(
            "Orphaned workspace scope reconciliation failed."
            + (f" {detail}" if detail else "")
        )


def stop_workspace_scope(workspace_fd: int, *, process_id: str, grace_seconds: float = 3.0) -> None:
    """Ask the root helper to stop one workspace-bound systemd scope and verify its cgroup is empty."""
    if isinstance(grace_seconds, bool) or not isinstance(grace_seconds, (int, float)) or not 0 <= grace_seconds <= 10:
        raise ValueError("Workspace scope stop grace period is invalid.")
    command = [*_helper_prefix(workspace_fd, mode="--stop", process_id=process_id), "--grace-ms", str(round(grace_seconds * 1000))]
    try:
        result = subprocess.run(
            command,
            env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=_SCOPE_STOP_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Workspace system-manager scope stop could not be completed.") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace")[-1200:].strip()
        raise RuntimeError(
            "Workspace system-manager scope stop was not verified."
            + (f" {detail}" if detail else "")
        )


def _terminate_startup_process(process: subprocess.Popen[bytes]) -> None:
    """Stop a failed startup process using bounded waits."""
    if process.poll() is not None:
        return

    try:
        process.terminate()
    except ProcessLookupError:
        return

    try:
        process.wait(timeout=3.0)
        return
    except subprocess.TimeoutExpired:
        pass

    try:
        process.kill()
    except ProcessLookupError:
        pass

    try:
        process.wait(timeout=3.0)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Workspace sandbox startup process did not exit after forced termination."
        ) from exc


def start_workspace_process(
    *,
    workspace_fd: int,
    argv: Sequence[str],
    environment: Mapping[str, str],
    process_id: str | None = None,
) -> subprocess.Popen[bytes]:
    """Start a process and wait for an acknowledgement from inside its sandbox.

    The root-owned helper pins /proc/<Executor PID>/fd/<N>, then systemd-run
    creates the scope. workspace_exec acknowledges only after verifying the
    system-manager restrictions and applying Landlock, immediately before
    replacing itself with the requested command.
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
    if process_id is None:
        process_id = secrets.token_urlsafe(18)
    command = workspace_launcher_argv(workspace_fd, argv, process_id=process_id)
    child_environment = dict(environment)
    package_root = str(Path(__file__).resolve().parents[1])
    inherited_pythonpath = child_environment.get("PYTHONPATH", "")
    child_environment["PYTHONPATH"] = package_root + (os.pathsep + inherited_pythonpath if inherited_pythonpath else "")
    process = subprocess.Popen(
        command,
        env=child_environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        close_fds=True,
        start_new_session=True,
        bufsize=0,
    )
    def cleanup_failed_start() -> None:
        termination_error: Exception | None = None
        try:
            _terminate_startup_process(process)
        except Exception as exc:
            termination_error = exc
        try:
            stop_workspace_scope(workspace_fd, process_id=process_id)
        except Exception as cleanup_error:
            raise RuntimeError(
                "Workspace startup failed and scope cleanup could not be verified."
            ) from cleanup_error
        if termination_error is not None:
            raise RuntimeError(
                "Workspace startup helper did not exit after bounded cleanup."
            ) from termination_error

    if process.stdout is None:
        cleanup_failed_start()
        raise RuntimeError("Workspace sandbox helper did not expose its startup stream.")

    try:
        acknowledgement = _read_startup_acknowledgement(
            process.stdout,
            timeout_seconds=_STARTUP_ACK_TIMEOUT_SECONDS,
        )
    except TimeoutError as exc:
        cleanup_failed_start()
        raise RuntimeError(
            "Workspace sandbox helper startup acknowledgement timed out."
        ) from exc
    except Exception:
        cleanup_failed_start()
        raise

    if acknowledgement != _READY:
        detail = acknowledgement.decode("utf-8", errors="replace").strip()
        cleanup_failed_start()
        raise RuntimeError(
            "Workspace sandbox helper failed before pinning the Project Store FD."
            + (f" {detail}" if detail else "")
        )
    return process
