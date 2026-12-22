from __future__ import annotations

import os
import stat
import sys

from .landlock import apply_workspace_landlock


def main() -> int:
    """Apply the workspace boundary in a fresh child, then replace it with the command."""
    private_tmp = False
    if len(sys.argv) >= 4 and sys.argv[1] == "--cwd":
        if sys.argv[2] != "--private-tmp" or sys.argv[3] != "--":
            raise SystemExit("usage: workspace_exec --cwd --private-tmp -- EXECUTABLE [ARG ...]")
        workspace_fd = os.open(".", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
        argv = sys.argv[4:]
        private_tmp = True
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

    # No shell is involved. Landlock remains active across exec.
    os.execvpe(argv[0], argv, os.environ)
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
