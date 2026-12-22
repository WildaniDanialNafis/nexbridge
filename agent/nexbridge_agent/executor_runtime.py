from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .approval_protocol import HMACGrantAuthority
from .executor_process_control import ExecutorProcessController
from .executor_processes import ExecutorProcessTable
from .executor_service import ExecutorRequestHandler, ExecutorUnixServer
from .service_runtime import ExecutorCommandSandbox


@dataclass(slots=True)
class ExecutorRuntime:
    """Fully composed Executor runtime; every process launch uses one sandbox."""

    sandbox: ExecutorCommandSandbox
    process_table: ExecutorProcessTable
    process_controller: ExecutorProcessController
    request_handler: ExecutorRequestHandler
    unix_server: ExecutorUnixServer

    def serve_forever(self) -> None:
        self.unix_server.serve_forever()

    def stop(self) -> None:
        self.unix_server.stop()

    def shutdown(self) -> None:
        self.stop()
        self.process_controller.shutdown()


def create_executor_runtime(
    *,
    granted_root: Path,
    granted_projects: set[str],
    broker_uid: int,
    authority: HMACGrantAuthority,
    cache_root: Path,
    inaccessible_paths: list[Path] | tuple[Path, ...],
    process_history_path: Path,
    socket_path: Path,
    broker_gid: int,
) -> ExecutorRuntime:
    """Build the only supported production composition for the dedicated Executor.

    The mandatory sandbox preflight runs before the IPC socket is exposed. A
    missing/rejected systemd property therefore prevents the service from
    accepting work. The same sandbox instance wraps one-shot and lifecycle
    process launches; callers cannot accidentally omit one of those paths.
    """
    root_input = Path(granted_root)
    if root_input.is_symlink():
        raise ValueError("Executor grant root must not be a symlink.")
    root = root_input.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Executor grant root must be a directory.")
    if not isinstance(granted_projects, set) or not granted_projects:
        raise ValueError("Executor project allowlist must be explicit and non-empty.")
    projects = frozenset(granted_projects)
    if any(not isinstance(name, str) or not name or name in {".", ".."} or "/" in name or "\\" in name for name in projects):
        raise ValueError("Executor project allowlist contains an invalid name.")
    if type(broker_uid) is not int or broker_uid < 0 or type(broker_gid) is not int or broker_gid < 0:
        raise ValueError("Broker IPC identity is invalid.")
    if not isinstance(authority, HMACGrantAuthority):
        raise ValueError("Executor runtime requires its grant authority.")
    history = Path(process_history_path)
    if not history.is_absolute() or history.is_symlink():
        raise ValueError("Executor process history path must be absolute and must not be a symlink.")
    if not Path(socket_path).is_absolute():
        raise ValueError("Executor socket path must be absolute.")

    sandbox = ExecutorCommandSandbox(
        cache_root=Path(cache_root),
        inaccessible_paths=inaccessible_paths,
        granted_root=root,
        granted_projects=set(projects),
    )
    first_project = root / sorted(projects)[0]
    if first_project.is_symlink() or not first_project.is_dir():
        raise ValueError("At least one explicitly granted project must exist before Executor startup.")
    sandbox.verify(first_project)

    process_table = ExecutorProcessTable(
        command_builder=sandbox,
        history_path=history,
    )
    process_controller = ExecutorProcessController(
        granted_root=root,
        granted_projects=set(projects),
        authority=authority,
        process_table=process_table,
    )
    request_handler = ExecutorRequestHandler(
        granted_root=root,
        broker_uid=broker_uid,
        authority=authority,
        process_controller=process_controller,
        command_builder=sandbox,
    )
    unix_server = ExecutorUnixServer(
        socket_path=Path(socket_path),
        handler=request_handler,
        socket_mode=0o660,
        socket_gid=broker_gid,
    )
    return ExecutorRuntime(
        sandbox=sandbox,
        process_table=process_table,
        process_controller=process_controller,
        request_handler=request_handler,
        unix_server=unix_server,
    )
