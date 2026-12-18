from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .landlock_sandbox import LandlockError, apply_execution_landlock, apply_no_socket_seccomp


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--workspace", required=True)
    if "--" not in sys.argv:
        raise SystemExit("Sandbox launcher requires an argv separator.")
    separator = sys.argv.index("--")
    options = parser.parse_args(sys.argv[1:separator])
    command = sys.argv[separator + 1:]
    if not command or any(not item or "\x00" in item for item in command):
        raise SystemExit("Sandbox launcher received an invalid command.")

    snapshot = Path(options.snapshot)
    workspace = Path(options.workspace)
    for child in (workspace / ".tmp", workspace / ".cache", workspace / ".npm"):
        child.mkdir(mode=0o700, parents=True, exist_ok=True)

    try:
        abi = apply_execution_landlock(snapshot_path=snapshot, workspace_path=workspace)
        apply_no_socket_seccomp()
    except (LandlockError, OSError, ValueError) as exc:
        print(f"NexBridge sandbox refused execution: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(125) from exc

    # No source-tree path is exposed as cwd, HOME, PATH, or a writable cache.
    try:
        os.chdir(workspace)
        child_environment = os.environ.copy()
        child_environment.pop("PYTHONPATH", None)
        child_environment.pop("PYTHONHOME", None)
        os.execvpe(command[0], command, child_environment)
    except OSError as exc:
        print(f"NexBridge sandbox could not exec command (Landlock ABI {abi}): {exc}", file=sys.stderr, flush=True)
        raise SystemExit(126) from exc


if __name__ == "__main__":
    main()
