from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

from .landlock import apply_workspace_landlock

_HOST_UID_MAP = [(0, 0, 4294967295)]
_SYSTEM_MANAGER_SOCKET_ENDPOINTS = (
    "/run/dbus/system_bus_socket",
    "/run/systemd/private",
)


def _verify_system_manager_endpoints_hidden() -> None:
    """Reject workspace scopes where either system-manager socket is still a socket."""
    for path in _SYSTEM_MANAGER_SOCKET_ENDPOINTS:
        try:
            info = os.stat(path)
        except (FileNotFoundError, PermissionError, NotADirectoryError):
            continue
        if stat.S_ISSOCK(info.st_mode):
            raise PermissionError(
                f"System-manager scope exposed protected manager socket: {path}"
            )


def _verify_system_manager_scope(hidden_paths: list[str]) -> None:
    """Verify key systemd effects before Landlock adds its own restrictions."""
    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
        uid_map_lines = Path("/proc/self/uid_map").read_text(encoding="ascii").splitlines()
        mountinfo = Path("/proc/self/mountinfo").read_text(encoding="ascii").splitlines()
    except OSError as exc:
        raise PermissionError("System-manager sandbox procfs evidence is unavailable.") from exc

    no_new_privileges = next(
        (line.split(":", 1)[1].strip() for line in status.splitlines() if line.startswith("NoNewPrivs:")),
        None,
    )
    if no_new_privileges != "1":
        raise PermissionError("System-manager scope did not enforce NoNewPrivileges.")

    try:
        uid_map = [tuple(int(field) for field in line.split()) for line in uid_map_lines]
    except ValueError as exc:
        raise PermissionError("System-manager user namespace mapping is malformed.") from exc
    if uid_map == _HOST_UID_MAP:
        raise PermissionError("System-manager scope did not create the required PrivateUsers namespace.")

    mounts: dict[str, set[str]] = {}
    for line in mountinfo:
        try:
            left, _right = line.split(" - ", 1)
            fields = left.split()
            if len(fields) >= 6:
                mountpoint = fields[4].replace("\\040", " ").replace("\\134", "\\\\")
                mounts[mountpoint] = set(fields[5].split(","))
        except ValueError:
            continue
    if "ro" not in mounts.get("/", set()):
        raise PermissionError("System-manager scope did not make the host filesystem read-only.")
    if "rw" not in mounts.get("/workspace", set()):
        raise PermissionError("System-manager scope did not bind the workspace as writable.")
    if "rw" not in mounts.get("/tmp", set()):
        raise PermissionError("System-manager scope did not provide its private writable tmp mount.")

    for path in hidden_paths:
        try:
            descriptor = os.open(
                path,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0),
            )
        except OSError:
            continue
        os.close(descriptor)
        raise PermissionError(f"System-manager scope exposed protected host directory: {path}")
    _verify_system_manager_endpoints_hidden()


def main() -> int:
    """Apply the workspace boundary in a fresh child, then replace it with the command."""
    private_tmp = False
    if len(sys.argv) >= 5 and sys.argv[1] == "--cwd":
        if sys.argv[2] != "--private-tmp" or sys.argv[3] != "--verify-scope":
            raise SystemExit(
                "usage: workspace_exec --cwd --private-tmp --verify-scope [HIDDEN_PATH ...] -- EXECUTABLE [ARG ...]"
            )
        try:
            separator = sys.argv.index("--", 4)
        except ValueError as exc:
            raise SystemExit("workspace command separator is missing") from exc
        hidden_paths = sys.argv[4:separator]
        argv = sys.argv[separator + 1:]
        workspace_fd = os.open(".", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
        private_tmp = True
        _verify_system_manager_scope(hidden_paths)
    else:
        if len(sys.argv) < 4 or sys.argv[2] != "--":
            raise SystemExit("usage: workspace_exec FD -- EXECUTABLE [ARG ...]")
        raw_fd = sys.argv[1]
        if not raw_fd.isascii() or not raw_fd.isdecimal():
            raise SystemExit("workspace descriptor must be a non-negative integer")
        workspace_fd = int(raw_fd)
        if workspace_fd < 3:
            raise SystemExit("workspace descriptor is invalid")
        argv = sys.argv[3:]

    if not argv or not argv[0] or any(not isinstance(part, str) or not part or "\x00" in part for part in argv):
        raise SystemExit("execution arguments are invalid")
    if not stat.S_ISDIR(os.fstat(workspace_fd).st_mode):
        raise SystemExit("workspace descriptor must refer to a directory")

    # The descriptor is either inherited from the trusted local launcher or
    # opened from the system-manager scope's fixed /workspace working directory.
    os.fchdir(workspace_fd)
    apply_workspace_landlock(workspace_fd, private_tmp=private_tmp)
    os.close(workspace_fd)

    # Acknowledge only from inside the validated system-manager scope.
    # The parent launcher treats this exact line as proof that scope setup,
    # namespace/mount checks, and Landlock application all completed.
    if private_tmp:
        os.write(1, b"NEXBRIDGE_WORKSPACE_FD_PINNED\n")

    # No shell is involved. Landlock remains active across exec.
    os.execvpe(argv[0], argv, os.environ)
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
