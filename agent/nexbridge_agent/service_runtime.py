from __future__ import annotations

import os
import re
import secrets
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
    "NEXBRIDGE_GRANT_PRIVATE_KEY_FILE",
    "NEXBRIDGE_GRANT_PUBLIC_KEY_FILE",
    "NEXBRIDGE_EXECUTOR_SOCKET",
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
    grant_private_key_file: Path
    grant_public_key_file: Path
    executor_socket: str
    executor_socket: str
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
    expected_owner_uid: int = 0,
    expected_mode: int = 0o640,
) -> tuple[bytes, object]:
    path = Path(path)
    _reject_symlink_components(path)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        validate_protected_file_metadata(
            info,
            expected_gid=info.st_gid,
            expected_owner_uid=expected_owner_uid,
            expected_mode=expected_mode,
            min_size=min_size,
            max_size=max_size,
        )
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
    private_key_file = Path(values["NEXBRIDGE_GRANT_PRIVATE_KEY_FILE"])
    public_key_file = Path(values["NEXBRIDGE_GRANT_PUBLIC_KEY_FILE"])
    executor_socket = values["NEXBRIDGE_EXECUTOR_SOCKET"]
    if not project_root.is_absolute() or ".." in project_root.parts or project_root == Path("/"):
        raise ValueError("Project root must be an explicit absolute non-root path.")
    for key_path in (private_key_file, public_key_file):
        if (
            not key_path.is_absolute()
            or not str(key_path).startswith("/etc/nexbridge/")
            or ".." in key_path.parts
        ):
            raise ValueError("Ed25519 key files must be stored under /etc/nexbridge without traversal.")
    if private_key_file == public_key_file:
        raise ValueError("Ed25519 private and public key paths must be different.")
    if not _BROKER_SOCKET.fullmatch(executor_socket) or executor_socket == values["NEXBRIDGE_BROKER_SOCKET"]:
        raise ValueError("Executor socket must use a distinct reserved @nexbridge- abstract namespace.")
    broker_socket = values["NEXBRIDGE_BROKER_SOCKET"]
    if not _BROKER_SOCKET.fullmatch(broker_socket):
        raise ValueError("Broker socket must use the reserved @nexbridge- abstract namespace.")

    raw_projects = [item.strip() for item in values["NEXBRIDGE_ALLOWED_PROJECTS"].split(",")]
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
        grant_private_key_file=private_key_file,
        grant_public_key_file=public_key_file,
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


def load_ed25519_private_key(path: Path, *, expected_owner_uid: int):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("The cryptography package is required for production grant signing.") from exc
    content, _info = _read_open_file(
        Path(path),
        expected_gid=None,
        min_size=32,
        max_size=32,
        expected_owner_uid=expected_owner_uid,
        expected_mode=0o400,
    )
    return Ed25519PrivateKey.from_private_bytes(content)


def load_ed25519_public_key(path: Path):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("The cryptography package is required for production grant verification.") from exc
    content, _info = _read_open_file(
        Path(path),
        expected_gid=0,
        min_size=32,
        max_size=32,
        expected_owner_uid=0,
        expected_mode=0o644,
    )
    return Ed25519PublicKey.from_public_bytes(content)


def load_grant_key(path: Path, *, expected_gid: int) -> bytes:
    content, _info = _read_open_file(
        Path(path),
        expected_gid=expected_gid,
        min_size=32,
        max_size=4096,
    )
    return content


def load_executor_instance_id(
    path: Path,
    *,
    expected_gid: int,
    expected_owner_uid: int,
) -> str:
    content, _info = _read_open_file(
        Path(path),
        expected_gid=expected_gid,
        min_size=64,
        max_size=64,
        expected_owner_uid=expected_owner_uid,
        expected_mode=0o640,
    )
    try:
        instance_id = content.decode("ascii")
    except UnicodeDecodeError as exc:
        raise PermissionError("Executor instance identifier must be ASCII hexadecimal.") from exc
    if not re.fullmatch(r"[A-Fa-f0-9]{64}", instance_id):
        raise PermissionError("Executor instance identifier must be exactly 64 hexadecimal characters.")
    return instance_id


def _write_executor_instance_file(target: Path, instance_id: str, *, shared_gid: int) -> None:
    parent_info = target.parent.lstat()
    if (
        not stat.S_ISDIR(parent_info.st_mode)
        or target.parent.is_symlink()
        or parent_info.st_uid != os.geteuid()
        or parent_info.st_gid != shared_gid
        or stat.S_IMODE(parent_info.st_mode) != 0o750
    ):
        raise PermissionError("Executor runtime directory must be owned by Executor, group-shared, and mode 0750.")

    temporary = target.parent / f".{target.name}.{secrets.token_hex(12)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        os.fchown(descriptor, os.geteuid(), shared_gid)
        os.fchmod(descriptor, 0o640)
        payload = instance_id.encode("ascii")
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("Could not write Executor instance identifier.")
            view = view[written:]
        os.fsync(descriptor)
    except Exception:
        os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise
    else:
        os.close(descriptor)
    try:
        os.replace(temporary, target)
        directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def write_executor_instance_id(path: Path, instance_id: str, *, shared_gid: int) -> None:
    target = Path(path)
    if (
        not target.is_absolute()
        or target.parent != Path("/run/nexbridge")
        or target.name != "executor.instance"
        or not isinstance(instance_id, str)
        or not re.fullmatch(r"[A-Fa-f0-9]{64}", instance_id)
        or type(shared_gid) is not int
        or shared_gid <= 0
    ):
        raise ValueError("Executor instance file configuration is invalid.")
    _write_executor_instance_file(target, instance_id, shared_gid=shared_gid)


def validate_executor_socket_metadata(
    parent_info: object,
    socket_info: object,
    *,
    expected_uid: int,
    expected_gid: int,
) -> None:
    if (
        not stat.S_ISDIR(parent_info.st_mode)
        or parent_info.st_uid != expected_uid
        or parent_info.st_gid != expected_gid
        or stat.S_IMODE(parent_info.st_mode) != 0o750
    ):
        raise PermissionError("Executor socket directory must be owned by Executor:shared and mode 0750.")
    if (
        not stat.S_ISSOCK(socket_info.st_mode)
        or socket_info.st_uid != expected_uid
        or socket_info.st_gid != expected_gid
        or stat.S_IMODE(socket_info.st_mode) != 0o660
        or socket_info.st_nlink != 1
    ):
        raise PermissionError("Executor socket must be a single-link Executor:shared socket with mode 0660.")


def validate_executor_socket_file(path: Path, *, expected_uid: int, expected_gid: int) -> Path:
    target = Path(path)
    if (
        not target.is_absolute()
        or target.parent != Path("/run/nexbridge")
        or not re.fullmatch(r"executor-[a-f0-9]{64}\.sock", target.name)
        or target.parent.is_symlink()
        or target.is_symlink()
    ):
        raise PermissionError("Executor socket path is not a valid per-instance runtime socket.")
    parent_info = target.parent.lstat()
    socket_info = target.lstat()
    validate_executor_socket_metadata(
        parent_info,
        socket_info,
        expected_uid=expected_uid,
        expected_gid=expected_gid,
    )
    if not os.access(target, os.W_OK, effective_ids=True):
        raise PermissionError("Broker UID cannot connect to the protected Executor socket.")
    return target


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
        project_read_access = os.X_OK if role in {"agent", "broker"} else os.R_OK | os.X_OK
        if not access(project, project_read_access) or not access(manifest, os.R_OK):
            raise PermissionError("Service identity cannot traverse the granted project and read its package manifest.")
        writable = access(project, os.W_OK)
        manifest_writable = access(manifest, os.W_OK)
        if role == "executor" and not writable:
            raise PermissionError("Executor must have write access to each explicitly granted project.")
        if role != "executor" and (writable or manifest_writable):
            raise PermissionError("Agent and Broker must have read-only project and package manifest access.")
    return resolved_root


def require_systemd_unit(unit_name: str, *, cgroup_file: Path = Path("/proc/self/cgroup")) -> None:
    if not isinstance(unit_name, str) or not re.fullmatch(r"[A-Za-z0-9_.@:-]{1,128}\.service", unit_name):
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
