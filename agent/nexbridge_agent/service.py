from __future__ import annotations

import os
import re
import signal
import stat
import sys
import threading
from pathlib import Path

from .approval import LocalApprovalGate
from .approval_protocol import Ed25519GrantSigner, Ed25519GrantVerifier
from .broker_service import OwnerBrokerServer
from .executor_service import ExecutorUnixServer
from .workspace_executor_service import WorkspaceExecutorRequestHandler
from .workspace_package_controller import WorkspacePackageScriptController
from .workspace_process_table import WorkspaceProcessTable
from .project_store import ProjectStore
from .project_store_client import ProjectStoreClient
from .project_store_runtime import load_project_store_config
from .project_store_service import ProjectStoreUnixServer
from .workspace_process_launcher import reconcile_workspace_scopes, validate_workspace_sandbox_helper
from .service_runtime import (
    load_grant_key,
    load_public_grant_key,
    parse_project_names,
    parse_uid,
    reject_extended_acl,
    require_distinct_project_store_uids,
    require_distinct_service_uids,
    validate_account_groups,
    validate_named_group_id,
    validate_project_root,
    validate_service_identity,
)

_INSTANCE_ID = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def _required(env: dict[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required for isolated NexBridge services.")
    return value


def _absolute_path(env: dict[str, str], name: str) -> Path:
    value = Path(_required(env, name))
    if not value.is_absolute() or value.is_symlink():
        raise RuntimeError(f"{name} must be an absolute, non-symlink path.")
    return value


def _common_config(env: dict[str, str]) -> dict:
    agent_uid = parse_uid("NEXBRIDGE_AGENT_UID", _required(env, "NEXBRIDGE_AGENT_UID"))
    broker_uid = parse_uid("NEXBRIDGE_BROKER_UID", _required(env, "NEXBRIDGE_BROKER_UID"))
    executor_uid = parse_uid("NEXBRIDGE_EXECUTOR_UID", _required(env, "NEXBRIDGE_EXECUTOR_UID"))
    approval_gid = parse_uid("NEXBRIDGE_APPROVAL_GID", _required(env, "NEXBRIDGE_APPROVAL_GID"))
    workspace_gid = parse_uid("NEXBRIDGE_WORKSPACE_GID", _required(env, "NEXBRIDGE_WORKSPACE_GID"))
    executor_rpc_gid = parse_uid("NEXBRIDGE_EXECUTOR_RPC_GID", _required(env, "NEXBRIDGE_EXECUTOR_RPC_GID"))
    require_distinct_service_uids(
        agent_uid=agent_uid,
        broker_uid=broker_uid,
        executor_uid=executor_uid,
    )
    projects = parse_project_names(_required(env, "NEXBRIDGE_PROJECTS"))
    project_root = validate_project_root(_absolute_path(env, "NEXBRIDGE_PROJECT_ROOT"), projects)
    instance_id = _required(env, "NEXBRIDGE_EXECUTOR_INSTANCE_ID")
    if not _INSTANCE_ID.fullmatch(instance_id):
        raise RuntimeError("NEXBRIDGE_EXECUTOR_INSTANCE_ID must be a random URL-safe identifier of 32–128 characters.")
    if min(approval_gid, workspace_gid, executor_rpc_gid) <= 0 or len({approval_gid, workspace_gid, executor_rpc_gid}) != 3:
        raise RuntimeError("Approval, workspace, and Executor RPC GIDs must be distinct non-root group IDs.")
    return {
        "agent_uid": agent_uid,
        "broker_uid": broker_uid,
        "executor_uid": executor_uid,
        "approval_gid": approval_gid,
        "workspace_gid": workspace_gid,
        "executor_rpc_gid": executor_rpc_gid,
        "projects": set(projects),
        "project_root": project_root,
        "instance_id": instance_id,
    }


def _require_group(gid: int, label: str) -> None:
    if gid not in {os.getegid(), *os.getgroups()}:
        raise PermissionError(f"NexBridge service must be a member of the {label} group.")


def _require_owner_tty() -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("Owner Broker must run in the logged-in owner's interactive terminal.")
    try:
        descriptor = os.open("/dev/tty", os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        raise RuntimeError("Owner Broker requires an accessible controlling /dev/tty.") from exc
    try:
        if not os.isatty(descriptor):
            raise RuntimeError("Owner Broker controlling terminal is not a TTY.")
    finally:
        os.close(descriptor)


def _workspace_executor_config(env: dict[str, str]) -> dict[str, int | str]:
    agent_uid = parse_uid("NEXBRIDGE_AGENT_UID", _required(env, "NEXBRIDGE_AGENT_UID"))
    broker_uid = parse_uid("NEXBRIDGE_BROKER_UID", _required(env, "NEXBRIDGE_BROKER_UID"))
    executor_uid = parse_uid("NEXBRIDGE_EXECUTOR_UID", _required(env, "NEXBRIDGE_EXECUTOR_UID"))
    project_store_uid = parse_uid("NEXBRIDGE_PROJECT_STORE_UID", _required(env, "NEXBRIDGE_PROJECT_STORE_UID"))
    workspace_gid = parse_uid("NEXBRIDGE_WORKSPACE_GID", _required(env, "NEXBRIDGE_WORKSPACE_GID"))
    executor_rpc_gid = parse_uid("NEXBRIDGE_EXECUTOR_RPC_GID", _required(env, "NEXBRIDGE_EXECUTOR_RPC_GID"))
    require_distinct_service_uids(agent_uid=agent_uid, broker_uid=broker_uid, executor_uid=executor_uid)
    require_distinct_project_store_uids(
        project_store_uid=project_store_uid,
        agent_uid=agent_uid,
        broker_uid=broker_uid,
        executor_uid=executor_uid,
    )
    instance_id = _required(env, "NEXBRIDGE_EXECUTOR_INSTANCE_ID")
    if not _INSTANCE_ID.fullmatch(instance_id):
        raise RuntimeError("NEXBRIDGE_EXECUTOR_INSTANCE_ID must be a random URL-safe identifier of 32–128 characters.")
    if workspace_gid <= 0 or executor_rpc_gid <= 0 or workspace_gid == executor_rpc_gid:
        raise RuntimeError("Workspace and Executor RPC GIDs must be distinct non-root group IDs.")
    return {
        "agent_uid": agent_uid,
        "broker_uid": broker_uid,
        "executor_uid": executor_uid,
        "project_store_uid": project_store_uid,
        "workspace_gid": workspace_gid,
        "executor_rpc_gid": executor_rpc_gid,
        "instance_id": instance_id,
    }


def _prepare_executor_socket_parent(parent: Path, *, expected_gid: int) -> None:
    """Set the service-created socket directory to the Broker IPC group."""
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or parent.is_symlink() or info.st_uid != os.geteuid():
        raise PermissionError("Executor socket runtime directory must be a real service-owned directory.")
    reject_extended_acl(parent, "Executor socket runtime directory")
    if info.st_gid != expected_gid:
        os.chown(parent, -1, expected_gid, follow_symlinks=False)
    os.chmod(parent, 0o750, follow_symlinks=False)
    verified = parent.lstat()
    if (
        verified.st_uid != os.geteuid()
        or verified.st_gid != expected_gid
        or stat.S_IMODE(verified.st_mode) != 0o750
    ):
        raise PermissionError("Executor socket runtime directory ownership or mode is invalid.")


def run_executor(env: dict[str, str] | None = None) -> None:
    values = dict(os.environ if env is None else env)
    config = _workspace_executor_config(values)
    executor_uid = int(config["executor_uid"])
    broker_uid = int(config["broker_uid"])
    project_store_uid = int(config["project_store_uid"])
    workspace_gid = int(config["workspace_gid"])
    executor_rpc_gid = int(config["executor_rpc_gid"])
    validate_service_identity("executor", expected_uid=executor_uid)
    validate_named_group_id("nexbridge-workspace", workspace_gid)
    validate_named_group_id("nexbridge-executor-rpc", executor_rpc_gid)
    validate_account_groups(
        executor_uid,
        required_groups={"nexbridge-workspace", "nexbridge-executor-rpc"},
        forbidden_groups={"nexbridge-approval", "nexbridge-project-read", "nexbridge-project-write"},
    )
    _require_group(executor_rpc_gid, "Executor RPC")
    _require_group(workspace_gid, "workspace")

    socket_path = _absolute_path(values, "NEXBRIDGE_EXECUTOR_SOCKET")
    _prepare_executor_socket_parent(socket_path.parent, expected_gid=executor_rpc_gid)
    project_store_socket = _absolute_path(values, "NEXBRIDGE_PROJECT_STORE_SOCKET")
    project_store_executor_socket = _absolute_path(values, "NEXBRIDGE_PROJECT_STORE_EXECUTOR_SOCKET")
    replay_db = _absolute_path(values, "NEXBRIDGE_EXECUTOR_REPLAY_DB")
    state_dir = replay_db.parent
    if state_dir.is_symlink() or not state_dir.is_dir():
        raise RuntimeError("Executor replay state directory must already exist.")
    public_key_file = _absolute_path(values, "NEXBRIDGE_GRANT_PUBLIC_KEY_FILE")
    public_key = load_public_grant_key(public_key_file, expected_owner_uid=0, expected_gid=0)
    authority = Ed25519GrantVerifier(
        public_key,
        str(config["instance_id"]),
        consumed_store_path=replay_db,
    )

    # Production execution requires the fixed root-owned system-manager helper.
    # The actual policy is exercised against the first approved workspace before
    # any command grant is consumed.
    validate_workspace_sandbox_helper()
    reconcile_workspace_scopes()

    project_store_client = ProjectStoreClient(
        socket_path=project_store_socket,
        workspace_socket_path=project_store_executor_socket,
        expected_uid=project_store_uid,
    )
    process_table = WorkspaceProcessTable(
        history_path=state_dir / "workspace-processes.sqlite3",
        scopes_reconciled=True,
    )
    controller = WorkspacePackageScriptController(
        project_store_client=project_store_client,
        executor_uid=executor_uid,
        authority=authority,
        process_table=process_table,
    )
    handler = WorkspaceExecutorRequestHandler(
        broker_uid=broker_uid,
        executor_uid=executor_uid,
        authority=authority,
        package_controller=controller,
    )
    server = ExecutorUnixServer(
        socket_path=socket_path,
        handler=handler,
        socket_mode=0o660,
        socket_gid=executor_rpc_gid,
    )
    signal.signal(signal.SIGTERM, lambda _signum, _frame: server.stop())
    signal.signal(signal.SIGINT, lambda _signum, _frame: server.stop())
    print("NexBridge path-free Workspace Executor ready; only the configured owner Broker UID is accepted.")
    try:
        server.serve_forever()
    finally:
        process_table.shutdown()


def _prepare_project_store_socket_parent(parent: Path, *, expected_gid: int) -> None:
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or parent.is_symlink() or info.st_uid != os.geteuid():
        raise PermissionError("Project Store socket runtime directory must be a real service-owned directory.")
    reject_extended_acl(parent, "Project Store socket runtime directory")
    if info.st_gid != expected_gid:
        os.chown(parent, -1, expected_gid, follow_symlinks=False)
    os.chmod(parent, 0o710, follow_symlinks=False)
    verified = parent.lstat()
    if verified.st_uid != os.geteuid() or verified.st_gid != expected_gid or stat.S_IMODE(verified.st_mode) != 0o710:
        raise PermissionError("Project Store socket runtime directory ownership or mode is invalid.")


def _create_project_store_ready_marker(path: Path) -> tuple[int, int]:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        0o444,
    )
    try:
        payload = f"pid={os.getpid()}\\n".encode("ascii")
        if os.write(descriptor, payload) != len(payload):
            raise OSError("Project Store readiness marker write was incomplete.")
        os.fchmod(descriptor, 0o444)
        os.fsync(descriptor)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o444:
            raise PermissionError("Project Store readiness marker ownership or mode is invalid.")
        identity = (info.st_dev, info.st_ino)
    finally:
        os.close(descriptor)
    parent_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    return identity


def _remove_project_store_ready_marker(path: Path, identity: tuple[int, int] | None) -> None:
    if identity is None:
        return
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and (info.st_dev, info.st_ino) == identity
    ):
        path.unlink()
        parent_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)

def run_project_store(env: dict[str, str] | None = None) -> None:
    values = dict(os.environ if env is None else env)
    config = load_project_store_config(values)
    validate_service_identity("project-store", expected_uid=config.service_uid)
    validate_named_group_id("nexbridge-approval", config.socket_gid)
    validate_account_groups(
        config.service_uid,
        required_groups={"nexbridge-approval", "nexbridge-project-read", "nexbridge-project-write", "nexbridge-workspace"},
        forbidden_groups={"nexbridge-executor-rpc"},
    )
    # The socket is group-readable/writable; fail startup if the configured
    # Broker identity cannot traverse its parent and connect to the socket.
    validate_account_groups(
        config.broker_uid,
        required_groups={"nexbridge-approval"},
    )
    _require_group(config.socket_gid, "Project Store socket")
    validate_named_group_id("nexbridge-workspace", config.workspace_gid)
    validate_named_group_id("nexbridge-project-write", config.project_write_gid)
    _require_group(config.workspace_gid, "workspace")
    _require_group(config.project_write_gid, "project-write")

    _prepare_project_store_socket_parent(config.socket_path.parent, expected_gid=config.socket_gid)
    _prepare_project_store_socket_parent(config.executor_socket_path.parent, expected_gid=config.workspace_gid)
    if config.ready_marker.exists() or config.ready_marker.is_symlink():
        raise FileExistsError("Project Store readiness marker already exists; stale readiness requires explicit inspection.")

    store = ProjectStore(
        source_root=config.source_root,
        store_root=config.store_root,
        workspace_gid=config.workspace_gid,
        project_write_gid=config.project_write_gid,
    )
    broker_server = ProjectStoreUnixServer(
        socket_path=config.socket_path,
        store=store,
        allowed_projects=config.allowed_projects,
        broker_uid=config.broker_uid,
        executor_uid=config.executor_uid,
        socket_gid=config.socket_gid,
    )
    executor_server = ProjectStoreUnixServer(
        socket_path=config.executor_socket_path,
        store=store,
        allowed_projects=config.allowed_projects,
        broker_uid=config.broker_uid,
        executor_uid=config.executor_uid,
        socket_gid=config.workspace_gid,
    )
    stop_requested = threading.Event()
    server_errors: list[BaseException] = []
    marker_identity: tuple[int, int] | None = None

    def stop_servers() -> None:
        stop_requested.set()
        broker_server.stop()
        executor_server.stop()

    def serve(server: ProjectStoreUnixServer) -> None:
        try:
            server.serve_forever()
        except BaseException as exc:
            server_errors.append(exc)
            stop_servers()
        finally:
            if not stop_requested.is_set():
                stop_servers()

    signal.signal(signal.SIGTERM, lambda _signum, _frame: stop_servers())
    signal.signal(signal.SIGINT, lambda _signum, _frame: stop_servers())
    broker_thread = threading.Thread(
        target=serve, args=(broker_server,),
        name="nexbridge-project-store-broker-socket", daemon=True,
    )
    executor_thread = threading.Thread(
        target=serve, args=(executor_server,),
        name="nexbridge-project-store-executor-socket", daemon=True,
    )
    threads = (broker_thread, executor_thread)
    try:
        broker_thread.start()
        executor_thread.start()
        if not broker_server.wait_until_ready(5.0) or not executor_server.wait_until_ready(5.0):
            raise RuntimeError("Project Store Broker and Executor socket endpoints did not both become ready.")
        marker_identity = _create_project_store_ready_marker(config.ready_marker)
        print("NexBridge Project Store ready; both authenticated sockets are live and the readiness marker is published.")
        while not stop_requested.wait(0.25):
            if not all(thread.is_alive() for thread in threads):
                stop_servers()
                break
    finally:
        stop_servers()
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=5)
        _remove_project_store_ready_marker(config.ready_marker, marker_identity)
    if any(thread.is_alive() for thread in threads):
        raise RuntimeError("Project Store socket server did not stop cleanly.")
    if server_errors:
        raise RuntimeError("Project Store socket server terminated unexpectedly.") from server_errors[0]


def run_broker(env: dict[str, str] | None = None) -> None:
    values = dict(os.environ if env is None else env)
    config = _common_config(values)
    validate_service_identity("broker", expected_uid=config["broker_uid"])
    validate_named_group_id("nexbridge-approval", config["approval_gid"])
    validate_named_group_id("nexbridge-executor-rpc", config["executor_rpc_gid"])
    validate_account_groups(config["broker_uid"], required_groups={"nexbridge-approval", "nexbridge-executor-rpc"})
    _require_group(config["approval_gid"], "approval")
    _require_group(config["executor_rpc_gid"], "Executor RPC")
    _require_owner_tty()

    socket_name = _required(values, "NEXBRIDGE_BROKER_SOCKET")
    if not socket_name.startswith("@"):
        raise RuntimeError("NEXBRIDGE_BROKER_SOCKET must be an abstract @nexbridge-* socket name.")
    executor_socket = _absolute_path(values, "NEXBRIDGE_EXECUTOR_SOCKET")
    project_store_socket = _absolute_path(values, "NEXBRIDGE_PROJECT_STORE_SOCKET")
    project_store_uid = parse_uid(
        "NEXBRIDGE_PROJECT_STORE_UID",
        _required(values, "NEXBRIDGE_PROJECT_STORE_UID"),
    )
    project_store_gid = parse_uid(
        "NEXBRIDGE_PROJECT_STORE_SOCKET_GID",
        _required(values, "NEXBRIDGE_PROJECT_STORE_SOCKET_GID"),
    )
    require_distinct_project_store_uids(
        project_store_uid=project_store_uid,
        agent_uid=config["agent_uid"],
        broker_uid=config["broker_uid"],
        executor_uid=config["executor_uid"],
    )
    validate_named_group_id("nexbridge-approval", project_store_gid)
    validate_account_groups(config["broker_uid"], required_groups={"nexbridge-approval", "nexbridge-executor-rpc"})
    _require_group(project_store_gid, "Project Store socket")
    project_store_client = ProjectStoreClient(
        socket_path=project_store_socket,
        expected_uid=project_store_uid,
    )
    private_key_file = _absolute_path(values, "NEXBRIDGE_GRANT_PRIVATE_KEY_FILE")
    private_key = load_grant_key(
        private_key_file,
        expected_gid=config["approval_gid"],
        expected_owner_uid=0,
    )
    authority = Ed25519GrantSigner(private_key, config["instance_id"])
    server = OwnerBrokerServer(
        socket_name=socket_name,
        agent_uid=config["agent_uid"],
        executor_socket_name=str(executor_socket),
        executor_uid=config["executor_uid"],
        granted_root=config["project_root"],
        granted_projects=config["projects"],
        prompt=LocalApprovalGate(),
        authority=authority,
        project_store_client=project_store_client,
        state_dir=Path.home() / ".local/state/nexbridge/broker",
    )
    signal.signal(signal.SIGTERM, lambda _signum, _frame: server.stop())
    signal.signal(signal.SIGINT, lambda _signum, _frame: server.stop())
    signal.signal(signal.SIGHUP, lambda _signum, _frame: server.stop())
    print("NexBridge Owner Broker ready; keep this terminal open for owner approvals.")
    server.serve_forever()


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"broker", "executor", "project-store"}:
        raise SystemExit("Usage: python -m nexbridge_agent.service {broker|executor|project-store}")
    if sys.argv[1] == "broker":
        run_broker()
    elif sys.argv[1] == "executor":
        run_executor()
    else:
        run_project_store()


if __name__ == "__main__":
    main()
