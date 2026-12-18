from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

_ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,80}$")
_ENV_VALUE = re.compile(r"^[A-Za-z0-9_ ./,@:+-]{1,4096}$")
_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
_BROKER_SOCKET = re.compile(r"^@nexbridge-[A-Za-z0-9_.-]{1,90}$")
_INSTANCE_ID = re.compile(r"^[A-Fa-f0-9-]{32,128}$")
_RUNTIME_KEYS = frozenset({
    "NEXBRIDGE_AGENT_UID",
    "NEXBRIDGE_BROKER_UID",
    "NEXBRIDGE_EXECUTOR_UID",
    "NEXBRIDGE_SHARED_GID",
    "NEXBRIDGE_PROJECT_ROOT",
    "NEXBRIDGE_ALLOWED_PROJECTS",
    "NEXBRIDGE_GRANT_KEY_FILE",
    "NEXBRIDGE_EXECUTOR_INSTANCE_ID",
    "NEXBRIDGE_EXECUTOR_SOCKET",
    "NEXBRIDGE_BROKER_SOCKET",
})


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    agent_uid: int
    broker_uid: int
    executor_uid: int
    shared_gid: int
    project_root: Path
    allowed_projects: frozenset[str]
    grant_key_file: Path
    executor_instance_id: str
    executor_socket: Path
    broker_socket: str


def parse_env_file_text(content: str, *, allowed_keys: set[str] | frozenset[str]) -> dict[str, str]:
    """Parse a deliberately small KEY=value format; never invoke a shell."""
    if not isinstance(content, str) or len(content.encode("utf-8")) > 16 * 1024:
        raise ValueError("Runtime environment file is empty, invalid, or too large.")
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"Invalid runtime environment line {line_number}.")
        key, value = line.split("=", 1)
        if not _ENV_KEY.fullmatch(key) or key not in allowed_keys:
            raise ValueError(f"Unknown runtime environment key on line {line_number}.")
        if key in values:
            raise ValueError(f"Duplicate runtime environment key on line {line_number}.")
        if not _ENV_VALUE.fullmatch(value):
            raise ValueError(f"Invalid runtime environment value on line {line_number}.")
        values[key] = value
    return values


def validate_protected_file_metadata(
    info: object,
    *,
    expected_gid: int,
    expected_owner_uid: int = 0,
    expected_mode: int = 0o640,
    min_size: int = 1,
    max_size: int = 16 * 1024,
) -> None:
    """Validate an already-open file descriptor's metadata, not a path lookup."""
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != expected_owner_uid
        or info.st_gid != expected_gid
        or stat.S_IMODE(info.st_mode) != expected_mode
        or info.st_nlink != 1
        or not min_size <= info.st_size <= max_size
    ):
        raise PermissionError("Protected runtime file ownership, mode, type, link count, or size is unsafe.")


def _reject_symlink_components(path: Path) -> None:
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError("Protected path must be absolute.")
    for component in reversed(candidate.parents):
        if component.is_symlink():
            raise PermissionError("Protected path contains a symlinked parent directory.")
    if candidate.is_symlink():
        raise PermissionError("Protected path must not be a symlink.")


def _read_open_file(
    path: Path,
    *,
    expected_gid: int | None,
    min_size: int,
    max_size: int,
) -> tuple[bytes, object]:
    path = Path(path)
    _reject_symlink_components(path)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
            raise PermissionError("Protected runtime file must be a root-owned regular file.")
        if stat.S_IMODE(info.st_mode) != 0o640 or info.st_nlink != 1:
            raise PermissionError("Protected runtime file must be root-owned, mode 0640, with one hard link.")
        if not min_size <= info.st_size <= max_size:
            raise PermissionError("Protected runtime file size is outside the permitted range.")
        if expected_gid is not None and info.st_gid != expected_gid:
            raise PermissionError("Protected runtime file group does not match the configured shared group.")
        chunks = bytearray()
        while len(chunks) <= max_size:
            part = os.read(descriptor, min(4096, max_size + 1 - len(chunks)))
            if not part:
                break
            chunks.extend(part)
        if not min_size <= len(chunks) <= max_size:
            raise PermissionError("Protected runtime file changed size while being read.")
        return bytes(chunks), info
    finally:
        os.close(descriptor)


def parse_runtime_values(values: dict[str, str]) -> RuntimeConfig:
    if not isinstance(values, dict) or set(values) != _RUNTIME_KEYS:
        missing = sorted(_RUNTIME_KEYS - set(values)) if isinstance(values, dict) else sorted(_RUNTIME_KEYS)
        raise ValueError(f"Runtime configuration must contain exactly the required keys; missing: {', '.join(missing)}.")

    def positive_integer(key: str) -> int:
        value = values[key]
        if not isinstance(value, str) or not value.isdecimal():
            raise ValueError(f"{key} must be a positive decimal integer.")
        parsed = int(value)
        if parsed <= 0:
            raise ValueError(f"{key} must be a positive decimal integer.")
        return parsed

    agent_uid = positive_integer("NEXBRIDGE_AGENT_UID")
    broker_uid = positive_integer("NEXBRIDGE_BROKER_UID")
    executor_uid = positive_integer("NEXBRIDGE_EXECUTOR_UID")
    shared_gid = positive_integer("NEXBRIDGE_SHARED_GID")
    if len({agent_uid, broker_uid, executor_uid}) != 3:
        raise ValueError("Agent, Broker, and Executor must use three distinct UIDs.")

    project_root = Path(values["NEXBRIDGE_PROJECT_ROOT"])
    key_file = Path(values["NEXBRIDGE_GRANT_KEY_FILE"])
    executor_socket = Path(values["NEXBRIDGE_EXECUTOR_SOCKET"])
    if not project_root.is_absolute() or ".." in project_root.parts or project_root == Path("/"):
        raise ValueError("Project root must be an explicit absolute non-root path.")
    if (
        not key_file.is_absolute()
        or not str(key_file).startswith("/etc/nexbridge/")
        or ".." in key_file.parts
    ):
        raise ValueError("Grant key must be stored under /etc/nexbridge without traversal.")
    if (
        not executor_socket.is_absolute()
        or not str(executor_socket).startswith("/run/nexbridge/")
        or ".." in executor_socket.parts
        or executor_socket == Path("/run/nexbridge")
    ):
        raise ValueError("Executor socket must be a file below /run/nexbridge.")
    broker_socket = values["NEXBRIDGE_BROKER_SOCKET"]
    if not _BROKER_SOCKET.fullmatch(broker_socket):
        raise ValueError("Broker socket must use the reserved @nexbridge- abstract namespace.")
    instance_id = values["NEXBRIDGE_EXECUTOR_INSTANCE_ID"]
    if not _INSTANCE_ID.fullmatch(instance_id):
        raise ValueError("Executor instance ID must be a fresh 32-128 character hexadecimal identifier.")

    raw_projects = values["NEXBRIDGE_ALLOWED_PROJECTS"].split(",")
    if not raw_projects or any(not item for item in raw_projects):
        raise ValueError("Allowed project list must be explicit and non-empty.")
    projects: set[str] = set()
    for name in raw_projects:
        if (
            not _PROJECT_NAME.fullmatch(name)
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
            or "\x00" in name
            or name in projects
        ):
            raise ValueError("Allowed project list contains an invalid or duplicate name.")
        projects.add(name)

    return RuntimeConfig(
        agent_uid=agent_uid,
        broker_uid=broker_uid,
        executor_uid=executor_uid,
        shared_gid=shared_gid,
        project_root=project_root,
        allowed_projects=frozenset(projects),
        grant_key_file=key_file,
        executor_instance_id=instance_id,
        executor_socket=executor_socket,
        broker_socket=broker_socket,
    )


def load_runtime_config(path: Path) -> RuntimeConfig:
    content, info = _read_open_file(
        Path(path),
        expected_gid=None,
        min_size=1,
        max_size=16 * 1024,
    )
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Runtime environment file must be UTF-8.") from exc
    values = parse_env_file_text(text, allowed_keys=_RUNTIME_KEYS)
    config = parse_runtime_values(values)
    if info.st_gid != config.shared_gid:
        raise PermissionError("Runtime environment file must belong to the configured Broker/Executor shared group.")
    return config


def load_grant_key(path: Path, *, expected_gid: int) -> bytes:
    content, _info = _read_open_file(
        Path(path),
        expected_gid=expected_gid,
        min_size=32,
        max_size=4096,
    )
    return content


def validate_service_identity(
    *,
    role: str,
    current_uid: int,
    current_groups: Iterable[int],
    agent_uid: int,
    broker_uid: int,
    executor_uid: int,
    shared_gid: int,
) -> None:
    if role not in {"agent", "broker", "executor"}:
        raise ValueError("Unknown NexBridge service role.")
    identities = (agent_uid, broker_uid, executor_uid)
    if any(type(uid) is not int or uid <= 0 for uid in identities) or len(set(identities)) != 3:
        raise ValueError("Agent, Broker, and Executor must have distinct non-root UIDs.")
    if type(shared_gid) is not int or shared_gid <= 0:
        raise ValueError("Broker/Executor shared group must be a non-root GID.")
    expected_uid = {"agent": agent_uid, "broker": broker_uid, "executor": executor_uid}[role]
    if type(current_uid) is not int or current_uid == 0 or current_uid != expected_uid:
        raise PermissionError(f"{role.title()} must run under its dedicated non-root service UID.")
    groups = set(current_groups)
    if role == "agent" and shared_gid in groups:
        raise PermissionError("Agent must not belong to the Broker/Executor credential group.")
    if role in {"broker", "executor"} and shared_gid not in groups:
        raise PermissionError("Broker and Executor must belong to the configured shared credential group.")


def validate_project_access(root: Path, projects: Iterable[str], *, role: str) -> Path:
    if role not in {"agent", "broker", "executor"}:
        raise ValueError("Unknown NexBridge project access role.")
    root_input = Path(root)
    _reject_symlink_components(root_input)
    resolved_root = root_input.resolve(strict=True)
    if not resolved_root.is_dir():
        raise PermissionError("Project root must be a directory.")
    access = lambda path, mode: os.access(path, mode, effective_ids=True)
    if not access(resolved_root, os.R_OK | os.X_OK) or access(resolved_root, os.W_OK):
        raise PermissionError("Project root must be readable/traversable but not writable by service identities.")

    names = list(projects)
    if not names:
        raise PermissionError("Project grant list must not be empty.")
    for name in names:
        if (
            not isinstance(name, str)
            or not _PROJECT_NAME.fullmatch(name)
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
        ):
            raise ValueError("Project grant contains an invalid project name.")
        candidate = resolved_root / name
        if candidate.is_symlink() or not candidate.is_dir():
            raise PermissionError("Granted project must be an immediate real directory.")
        project = candidate.resolve(strict=True)
        if project.parent != resolved_root:
            raise PermissionError("Granted project escapes the configured project root.")
        manifest = project / "package.json"
        if manifest.is_symlink() or not manifest.is_file():
            raise PermissionError("Granted project must contain a regular non-symlink package.json.")
        if not access(project, os.R_OK | os.X_OK) or not access(manifest, os.R_OK):
            raise PermissionError("Service identity cannot read the granted project and package manifest.")
        writable = access(project, os.W_OK)
        manifest_writable = access(manifest, os.W_OK)
        if role == "executor" and not writable:
            raise PermissionError("Executor must have write access to each explicitly granted project.")
        if role != "executor" and (writable or manifest_writable):
            raise PermissionError("Agent and Broker must have read-only project and package manifest access.")
    return resolved_root


def require_systemd_unit(unit_name: str, *, cgroup_file: Path = Path("/proc/self/cgroup")) -> None:
    if not isinstance(unit_name, str) or not re.fullmatch(r"[A-Za-z0-9_.@:-]{1,128}\\.service", unit_name):
        raise ValueError("Expected systemd service unit name is invalid.")
    try:
        lines = Path(cgroup_file).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise PermissionError("Production runtime must be launched by its dedicated systemd unit.") from exc
    for line in lines:
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        if unit_name in Path(parts[2]).parts:
            return
    raise PermissionError(f"Process is not running inside {unit_name}.")


def require_controlling_tty() -> None:
    descriptor = -1
    try:
        descriptor = os.open("/dev/tty", os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
        if not os.isatty(descriptor):
            raise RuntimeError("Owner Broker requires an interactive controlling terminal.")
    except OSError as exc:
        raise RuntimeError("Owner Broker must run in an interactive terminal; headless approval is disabled.") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
