from __future__ import annotations

import argparse
import os
import secrets
import signal
import stat
import sys
from pathlib import Path

from .approval_protocol import Ed25519GrantAuthority
from .executor_process_control import ExecutorProcessController
from .executor_service import ExecutorRequestHandler, ExecutorUnixServer
from .service_runtime import (
    load_ed25519_public_key,
    load_runtime_config,
    require_systemd_unit,
    validate_project_access,
    validate_service_identity,
)


def _executor_state_store(path: Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute() or ".." in candidate.parts or candidate.is_symlink():
        raise PermissionError("Executor state directory must be an absolute non-symlink path.")
    candidate.mkdir(mode=0o700, parents=False, exist_ok=True)
    info = candidate.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
        or candidate.resolve(strict=True) != candidate
    ):
        raise PermissionError("Executor state directory must be a real 0700 directory owned by the Executor UID.")
    return candidate


def run(env_file: Path) -> None:
    config = load_runtime_config(env_file)
    validate_service_identity(
        role="executor",
        current_uid=os.geteuid(),
        current_groups=set(os.getgroups()) | {os.getegid()},
        agent_uid=config.agent_uid,
        broker_uid=config.broker_uid,
        executor_uid=config.executor_uid,
        shared_gid=config.shared_gid,
    )
    require_systemd_unit("nexbridge-executor.service")
    project_root = validate_project_access(
        config.project_root,
        config.allowed_projects,
        role="executor",
    )
    public_key = load_ed25519_public_key(config.grant_public_key_file)
    instance_id = secrets.token_hex(32)
    authority = Ed25519GrantAuthority(
        executor_instance_id=instance_id,
        public_key=public_key,
    )
    state_root = _executor_state_store(Path("/var/lib/nexbridge-executor"))
    snapshot_store = _executor_state_store(state_root / "snapshots")
    workspace_store = _executor_state_store(state_root / "workspaces")
    process_controller = ExecutorProcessController(
        granted_root=project_root,
        granted_projects=set(config.allowed_projects),
        authority=authority,
        snapshot_store=snapshot_store,
        workspace_store=workspace_store,
    )
    handler = ExecutorRequestHandler(
        granted_root=project_root,
        broker_uid=config.broker_uid,
        authority=authority,
        process_controller=process_controller,
    )
    server = ExecutorUnixServer(
        socket_path=Path(config.executor_socket),
        handler=handler,
        socket_mode=0o600,
    )
    signal.signal(signal.SIGTERM, lambda _signum, _frame: server.stop())
    print("NexBridge Executor ready; only the configured Broker UID is accepted.", flush=True)
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="NexBridge isolated Executor service")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path("/etc/nexbridge/runtime.env"),
        help="root-owned 0640 runtime configuration file",
    )
    args = parser.parse_args()
    try:
        run(args.env_file)
    except Exception as exc:
        print(f"NexBridge Executor refused to start: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
