from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .service_runtime import (
    parse_project_names,
    parse_uid,
    require_distinct_project_store_uids,
    validate_project_root,
)


@dataclass(frozen=True)
class ProjectStoreRuntimeConfig:
    service_uid: int
    agent_uid: int
    broker_uid: int
    executor_uid: int
    socket_gid: int
    workspace_gid: int
    project_write_gid: int
    allowed_projects: frozenset[str]
    source_root: Path
    store_root: Path
    socket_path: Path
    executor_socket_path: Path
    ready_marker: Path


def _required(env: dict[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required for the Project Store service.")
    return value


def _absolute_existing_directory(env: dict[str, str], name: str) -> Path:
    raw = Path(_required(env, name))
    if not raw.is_absolute() or raw.is_symlink():
        raise ValueError(f"{name} must be an absolute, non-symlink path.")
    resolved = raw.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError(f"{name} must identify an existing directory.")
    return resolved


def _absolute_socket_path(env: dict[str, str], name: str) -> Path:
    path = Path(_required(env, name))
    if not path.is_absolute() or path.is_symlink() or not path.parent.is_dir():
        raise ValueError(f"{name} must be an absolute socket path in an existing directory.")
    if len(os.fsencode(path)) >= 108:
        raise ValueError(f"{name} exceeds the Linux AF_UNIX path limit.")
    return path


def load_project_store_config(env: dict[str, str]) -> ProjectStoreRuntimeConfig:
    service_uid = parse_uid(
        "NEXBRIDGE_PROJECT_STORE_UID",
        _required(env, "NEXBRIDGE_PROJECT_STORE_UID"),
    )
    agent_uid = parse_uid("NEXBRIDGE_AGENT_UID", _required(env, "NEXBRIDGE_AGENT_UID"))
    broker_uid = parse_uid("NEXBRIDGE_BROKER_UID", _required(env, "NEXBRIDGE_BROKER_UID"))
    executor_uid = parse_uid("NEXBRIDGE_EXECUTOR_UID", _required(env, "NEXBRIDGE_EXECUTOR_UID"))
    socket_gid = parse_uid("NEXBRIDGE_PROJECT_STORE_SOCKET_GID", _required(env, "NEXBRIDGE_PROJECT_STORE_SOCKET_GID"))
    workspace_gid = parse_uid("NEXBRIDGE_WORKSPACE_GID", _required(env, "NEXBRIDGE_WORKSPACE_GID"))
    project_write_gid = parse_uid("NEXBRIDGE_PROJECT_WRITE_GID", _required(env, "NEXBRIDGE_PROJECT_WRITE_GID"))
    require_distinct_project_store_uids(
        project_store_uid=service_uid,
        agent_uid=agent_uid,
        broker_uid=broker_uid,
        executor_uid=executor_uid,
    )
    if min(socket_gid, workspace_gid, project_write_gid) <= 0 or len({socket_gid, workspace_gid, project_write_gid}) != 3:
        raise ValueError("Project Store socket, workspace and project-write GIDs must be distinct non-root group IDs.")

    projects = parse_project_names(_required(env, "NEXBRIDGE_PROJECTS"))
    source_root = _absolute_existing_directory(env, "NEXBRIDGE_PROJECT_ROOT")
    validate_project_root(source_root, projects)
    source_info = source_root.stat(follow_symlinks=False)
    source_mode = source_info.st_mode & 0o7777
    if source_info.st_gid != project_write_gid or source_mode & 0o2070 != 0o2070:
        raise PermissionError("Project root must be setgid and group-writable/searchable by the dedicated project-write group.")
    if source_info.st_uid == service_uid:
        raise PermissionError("Project root owner must remain separate from the Project Store service identity.")
    store_root = _absolute_existing_directory(env, "NEXBRIDGE_PROJECT_STORE_ROOT")
    if store_root == source_root or store_root.is_relative_to(source_root) or source_root.is_relative_to(store_root):
        raise ValueError("Project Store storage and source roots must not contain one another.")
    socket_path = _absolute_socket_path(env, "NEXBRIDGE_PROJECT_STORE_SOCKET")
    executor_socket_path = _absolute_socket_path(env, "NEXBRIDGE_PROJECT_STORE_EXECUTOR_SOCKET")
    if socket_path == executor_socket_path or socket_path.parent == executor_socket_path.parent:
        raise ValueError("Broker and Executor Project Store sockets require distinct paths and parent directories.")
    ready_marker = Path(_required(env, "NEXBRIDGE_PROJECT_STORE_READY_MARKER"))
    if (
        not ready_marker.is_absolute()
        or ready_marker.is_symlink()
        or ready_marker.parent != socket_path.parent
        or not ready_marker.parent.is_dir()
        or len(os.fsencode(ready_marker)) >= 4096
    ):
        raise ValueError("Project Store readiness marker must be a non-symlink file in the Broker socket runtime directory.")
    for candidate in (socket_path, executor_socket_path, ready_marker):
        if candidate.is_relative_to(source_root) or candidate.is_relative_to(store_root):
            raise ValueError("Project Store sockets and readiness marker must be outside source and storage roots.")

    return ProjectStoreRuntimeConfig(
        service_uid=service_uid,
        agent_uid=agent_uid,
        broker_uid=broker_uid,
        executor_uid=executor_uid,
        socket_gid=socket_gid,
        workspace_gid=workspace_gid,
        project_write_gid=project_write_gid,
        allowed_projects=projects,
        source_root=source_root,
        store_root=store_root,
        socket_path=socket_path,
        executor_socket_path=executor_socket_path,
        ready_marker=ready_marker,
    )
