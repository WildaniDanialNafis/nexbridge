from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from .approval import LocalApprovalGate
from .approval_protocol import HMACGrantAuthority
from .broker_service import OwnerBrokerServer
from .service_runtime import (
    load_executor_instance_id,
    load_grant_key,
    load_runtime_config,
    require_controlling_tty,
    validate_executor_socket_file,
    validate_project_access,
    validate_service_identity,
)


def run(env_file: Path) -> None:
    config = load_runtime_config(env_file)
    validate_service_identity(
        role="broker",
        current_uid=os.geteuid(),
        current_groups=set(os.getgroups()) | {os.getegid()},
        agent_uid=config.agent_uid,
        broker_uid=config.broker_uid,
        executor_uid=config.executor_uid,
        shared_gid=config.shared_gid,
    )
    project_root = validate_project_access(
        config.project_root,
        config.allowed_projects,
        role="broker",
    )
    secret = load_grant_key(config.grant_key_file, expected_gid=config.shared_gid)
    instance_id = load_executor_instance_id(
        config.executor_instance_file,
        expected_gid=config.shared_gid,
        expected_owner_uid=config.executor_uid,
    )
    executor_socket = validate_executor_socket_file(
        Path(f"/run/nexbridge/executor-{instance_id}.sock"),
        expected_uid=config.executor_uid,
        expected_gid=config.shared_gid,
    )
    authority = HMACGrantAuthority(secret, instance_id)

    # The Broker deliberately stays attached to the owner's terminal. A
    # detached service cannot safely satisfy the existing out-of-band prompt.
    require_controlling_tty()
    server = OwnerBrokerServer(
        socket_name=config.broker_socket,
        agent_uid=config.agent_uid,
        executor_socket_name=str(executor_socket),
        executor_uid=config.executor_uid,
        granted_root=project_root,
        granted_projects=set(config.allowed_projects),
        prompt=LocalApprovalGate(),
        authority=authority,
    )

    signal.signal(signal.SIGTERM, lambda _signum, _frame: server.stop())
    print(
        "NexBridge Owner Broker ready; owner approval is required for every mutation. "
        "Keep this terminal open.",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="NexBridge interactive owner-approval Broker")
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
        print(f"NexBridge Broker refused to start: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
