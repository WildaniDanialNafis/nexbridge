from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from .approval import LocalApprovalGate
from .approval_protocol import Ed25519GrantAuthority
from .broker_service import OwnerBrokerServer, request_executor_instance_id
from .service_runtime import (
    load_ed25519_private_key,
    load_ed25519_public_key,
    load_runtime_config,
    require_controlling_tty,
    validate_ed25519_key_pair,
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
    require_controlling_tty()
    project_root = validate_project_access(
        config.project_root,
        config.allowed_projects,
        role="broker",
    )
    private_key = load_ed25519_private_key(
        config.grant_private_key_file,
        expected_owner_uid=config.broker_uid,
    )
    public_key = load_ed25519_public_key(config.grant_public_key_file)
    validate_ed25519_key_pair(private_key, public_key)
    instance_id = request_executor_instance_id(
        config.executor_socket,
        executor_uid=config.executor_uid,
        executor_gid=config.shared_gid,
    )
    authority = Ed25519GrantAuthority(
        executor_instance_id=instance_id,
        private_key=private_key,
        public_key=public_key,
    )

    # The Broker deliberately stays attached to the owner's terminal. A
    # detached service cannot safely satisfy the existing out-of-band prompt.
    server = OwnerBrokerServer(
        socket_name=config.broker_socket,
        agent_uid=config.agent_uid,
        executor_socket_name=config.executor_socket,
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
