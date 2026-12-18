from __future__ import annotations

import os
import re
import stat
from pathlib import Path

_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
_UID = re.compile(r"^(?:0|[1-9][0-9]{0,9})$")
_SAFE_SYSTEMD_PATH = re.compile(r"^/[A-Za-z0-9_./-]+$")


def parse_uid(name: str, value: str) -> int:
    if not isinstance(name, str) or not isinstance(value, str) or not _UID.fullmatch(value):
        raise ValueError(f"{name} must be a canonical non-negative decimal UID.")
    return int(value)


def parse_project_names(value: str) -> frozenset[str]:
    if not isinstance(value, str) or not value:
        raise ValueError("An explicit, non-empty project allowlist is required.")
    names = value.split(",")
    if any(not item or item != item.strip() for item in names):
        raise ValueError("Project allowlist entries must not be empty or padded.")
    if any(
        not _PROJECT_NAME.fullmatch(name)
        or name in {".", ".."}
        or "/" in name
        or "\\\\" in name
        or "\\x00" in name
        for name in names
    ):
        raise ValueError("Project allowlist contains an invalid project name.")
    if len(set(names)) != len(names):
        raise ValueError("Project allowlist must not contain duplicate names.")
    return frozenset(names)


def require_distinct_service_uids(*, agent_uid: int, broker_uid: int, executor_uid: int) -> None:
    values = (agent_uid, broker_uid, executor_uid)
    if any(type(value) is not int or value <= 0 for value in values):
        raise ValueError("Agent, Broker, and Executor must use non-root numeric UIDs.")
    if len(set(values)) != 3:
        raise ValueError("Agent, Broker, and Executor UIDs must be distinct.")


def validate_service_identity(role: str, *, expected_uid: int, current_uid: int | None = None) -> None:
    if role not in {"agent", "broker", "executor"}:
        raise ValueError("Unknown NexBridge service role.")
    if type(expected_uid) is not int or expected_uid <= 0:
        raise ValueError(f"{role} expected UID must be non-root.")
    actual_uid = os.geteuid() if current_uid is None else current_uid
    if type(actual_uid) is not int or actual_uid == 0 or actual_uid != expected_uid:
        raise PermissionError(f"{role} must run as its explicitly configured non-root UID.")


def validate_project_root(root_path: Path, projects: set[str] | frozenset[str]) -> Path:
    root_input = Path(root_path)
    if not root_input.is_absolute() or root_input.is_symlink():
        raise ValueError("Production project root must be an absolute, non-symlink path.")
    root = root_input.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Production project root must be a directory.")
    protected_homes = {Path("/home"), Path("/root"), Path.home()}
    for home in protected_homes:
        try:
            root.relative_to(home.resolve(strict=False))
        except ValueError:
            continue
        raise ValueError("Production project root must be outside owner/service home directories.")
    if not isinstance(projects, (set, frozenset)) or not projects:
        raise ValueError("An explicit, non-empty project allowlist is required.")
    for name in projects:
        if (
            not isinstance(name, str)
            or not _PROJECT_NAME.fullmatch(name)
            or name in {".", ".."}
            or "/" in name
            or "\\\\" in name
            or "\\x00" in name
        ):
            raise ValueError("Project allowlist contains an invalid project name.")
        project = root / name
        if project.is_symlink() or not project.is_dir():
            raise ValueError(f"Granted project {name!r} must be a real directory.")
        manifest = project / "package.json"
        try:
            metadata = manifest.lstat()
        except FileNotFoundError as exc:
            raise ValueError(f"Granted project {name!r} has no regular package.json.") from exc
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"Granted project {name!r} package.json must be a regular non-symlink file.")
    return root


def load_grant_key(
    path: Path,
    *,
    expected_gid: int,
    expected_owner_uid: int = 0,
) -> bytes:
    key_path = Path(path)
    if not key_path.is_absolute() or key_path.is_symlink():
        raise PermissionError("Grant key path must be absolute and must not be a symlink.")
    try:
        parent = key_path.parent.lstat()
        metadata = key_path.lstat()
    except OSError as exc:
        raise PermissionError("Grant key is unavailable.") from exc
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_owner_uid
        or stat.S_IMODE(parent.st_mode) & 0o022
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != expected_owner_uid
        or metadata.st_gid != expected_gid
        or stat.S_IMODE(metadata.st_mode) != 0o640
        or metadata.st_nlink != 1
    ):
        raise PermissionError("Grant key ownership or permissions are not secure.")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(key_path, flags)
    except OSError as exc:
        raise PermissionError("Grant key could not be opened safely.") from exc
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_dev != metadata.st_dev
            or opened.st_ino != metadata.st_ino
            or opened.st_uid != expected_owner_uid
            or opened.st_gid != expected_gid
            or stat.S_IMODE(opened.st_mode) != 0o640
            or opened.st_nlink != 1
        ):
            raise PermissionError("Grant key changed while opening.")
        chunks = bytearray()
        while len(chunks) <= 128:
            chunk = os.read(descriptor, 129 - len(chunks))
            if not chunk:
                break
            chunks.extend(chunk)
        if not 32 <= len(chunks) <= 128:
            raise PermissionError("Grant key must contain between 32 and 128 raw bytes.")
        return bytes(chunks)
    finally:
        os.close(descriptor)


def _safe_absolute_path(value: Path, label: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError(f"{label} must be an absolute, non-symlink path.")
    resolved = path.resolve(strict=True)
    if not _SAFE_SYSTEMD_PATH.fullmatch(str(resolved)):
        raise ValueError(f"{label} contains characters unsupported by the systemd sandbox.")
    return resolved


def _overlaps(left: Path, right: Path) -> bool:
    try:
        left.relative_to(right)
        return True
    except ValueError:
        pass
    try:
        right.relative_to(left)
        return True
    except ValueError:
        return False


def build_executor_sandbox_command(
    argv: list[str],
    *,
    project_path: Path,
    cache_path: Path,
    inaccessible_paths: list[Path] | tuple[Path, ...],
    systemd_run: str,
) -> list[str]:
    if (
        not isinstance(argv, list)
        or not argv
        or any(not isinstance(part, str) or not part or "\\x00" in part for part in argv)
    ):
        raise ValueError("Executor sandbox requires a non-empty, NUL-free argv.")
    if not isinstance(systemd_run, str) or not Path(systemd_run).is_absolute():
        raise ValueError("Executor sandbox requires an absolute systemd-run executable.")
    project = _safe_absolute_path(project_path, "Project path")
    cache = _safe_absolute_path(cache_path, "Cache path")
    if not project.is_dir() or not cache.is_dir() or project == cache:
        raise ValueError("Project and cache must be separate existing directories.")
    if not isinstance(inaccessible_paths, (list, tuple)) or not inaccessible_paths:
        raise ValueError("Executor sandbox must hide its authority and service state paths.")
    hidden = [_safe_absolute_path(path, "Inaccessible path") for path in inaccessible_paths]
    if len(set(hidden)) != len(hidden):
        raise ValueError("Executor sandbox inaccessible paths must be unique.")
    for path in hidden:
        if any(_overlaps(path, writable) for writable in (project, cache)):
            raise ValueError("Executor sandbox must not hide or expose overlapping project/cache paths.")

    properties = [
        "NoNewPrivileges=yes",
        "PrivateUsers=yes",
        "ProtectSystem=strict",
        f"ReadWritePaths={project} {cache}",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "PrivateDevices=yes",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictRealtime=yes",
        "ProtectProc=invisible",
        "ProcSubset=pid",
        "UnsetEnvironment=XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS",
        "UMask=0077",
        "InaccessiblePaths=" + " ".join(str(path) for path in hidden),
    ]
    command = [systemd_run, "--user", "--scope", "--quiet", "--collect"]
    command.extend(f"--property={item}" for item in properties)
    command.extend([
        f"--working-directory={project}",
        f"--setenv=HOME={project}",
        f"--setenv=XDG_CACHE_HOME={cache / 'xdg'}",
        f"--setenv=npm_config_cache={cache / 'npm'}",
        f"--setenv=PNPM_STORE_DIR={cache / 'pnpm-store'}",
        f"--setenv=YARN_CACHE_FOLDER={cache / 'yarn'}",
        f"--setenv=BUN_INSTALL_CACHE_DIR={cache / 'bun'}",
        "--",
    ])
    command.extend(argv)
    return command
