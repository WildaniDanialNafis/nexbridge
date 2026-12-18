from __future__ import annotations

import argparse
import os
import secrets
import signal
import sys
from pathlib import Path

from .approval_protocol import HMACGrantAuthority
from .executor_process_control import ExecutorProcessController
from .executor_service import ExecutorRequestHandler, ExecutorUnixServer
from .service_runtime import (
    load_grant_key,
    load_runtime_config,
    write_executor_instance_id,
    require_systemd_unit,
    validate_project_access,
    validate_service_identity,
)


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
    secret = load_grant_key(config.grant_key_file, expected_gid=config.shared_gid)
    instance_id = secrets.token_hex(32)
    write_executor_instance_id(
        config.executor_instance_file,
        instance_id,
        shared_gid=config.shared_gid,
    )
    authority = HMACGrantAuthority(secret, instance_id)
    process_controller = ExecutorProcessController(
        granted_root=project_root,
        granted_projects=set(config.allowed_projects),
        authority=authority,
    )
    handler = ExecutorRequestHandler(
        granted_root=project_root,
        broker_uid=config.broker_uid,
        authority=authority,
        process_controller=process_controller,
    )
    server = ExecutorUnixServer(
        socket_path=Path(f"/run/nexbridge/executor-{instance_id}.sock"),
        handler=handler,
        socket_mode=0o660,
        socket_gid=config.shared_gid,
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
