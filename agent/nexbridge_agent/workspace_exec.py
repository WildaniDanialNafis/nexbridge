from __future__ import annotations

import os
import sys

from .landlock import apply_workspace_landlock


def main() -> int:
    """Apply the workspace boundary in a fresh child, then replace it with the command."""
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        raise SystemExit("usage: python -m nexbridge_agent.workspace_exec FD -- EXECUTABLE [ARG ...]")
    raw_fd = sys.argv[1]
    if not raw_fd.isascii() or not raw_fd.isdecimal():
        raise SystemExit("workspace descriptor must be a non-negative integer")
    workspace_fd = int(raw_fd)
    if workspace_fd < 3 or not sys.argv[3]:
        raise SystemExit("workspace descriptor or executable is invalid")

    argv = sys.argv[3:]
    if any(not isinstance(part, str) or not part or "\x00" in part for part in argv):
        raise SystemExit("execution arguments are invalid")

    # The descriptor must be inherited explicitly by the trusted launcher.
    os.fchdir(workspace_fd)
    apply_workspace_landlock(workspace_fd)
    os.close(workspace_fd)

    # No shell is involved. Landlock remains active across exec.
    os.execvpe(argv[0], argv, os.environ)
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
