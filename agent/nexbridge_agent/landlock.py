from __future__ import annotations

import ctypes
import errno
import os
import platform
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


_LANDLOCK_CREATE_RULESET = 444
_LANDLOCK_ADD_RULE = 445
_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2
_SECCOMP_RET_KILL_PROCESS = 0x80000000
_SECCOMP_RET_ERRNO = 0x00050000
_SECCOMP_RET_ALLOW = 0x7FFF0000
_MIN_ABI = 3
_MAX_REVIEWED_ABI = 11
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_PATH = getattr(os, "O_PATH", 0)
_DIRECTORY_FLAG = getattr(os, "O_DIRECTORY", 0)

_FS_EXECUTE = 1 << 0
_FS_WRITE_FILE = 1 << 1
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_FS_REMOVE_DIR = 1 << 4
_FS_REMOVE_FILE = 1 << 5
_FS_MAKE_CHAR = 1 << 6
_FS_MAKE_DIR = 1 << 7
_FS_MAKE_REG = 1 << 8
_FS_MAKE_SOCK = 1 << 9
_FS_MAKE_FIFO = 1 << 10
_FS_MAKE_BLOCK = 1 << 11
_FS_MAKE_SYM = 1 << 12
_FS_REFER = 1 << 13
_FS_TRUNCATE = 1 << 14
_FS_IOCTL_DEV = 1 << 15
_FS_RESOLVE_UNIX = 1 << 16

_READ_EXECUTE = _FS_EXECUTE | _FS_READ_FILE | _FS_READ_DIR
_WORKSPACE_BASE = (
    _FS_EXECUTE
    | _FS_WRITE_FILE
    | _FS_READ_FILE
    | _FS_READ_DIR
    | _FS_REMOVE_DIR
    | _FS_REMOVE_FILE
    | _FS_MAKE_DIR
    | _FS_MAKE_REG
    | _FS_MAKE_SOCK
    | _FS_MAKE_FIFO
    | _FS_MAKE_SYM
    | _FS_REFER
    | _FS_TRUNCATE
)


class LandlockUnavailable(RuntimeError):
    """Raised when the kernel cannot provide the required Landlock boundary."""


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
    ]


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_ushort),
        ("jt", ctypes.c_ubyte),
        ("jf", ctypes.c_ubyte),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_ushort),
        ("filters", ctypes.POINTER(_SockFilter)),
    ]


@dataclass(frozen=True, slots=True)
class LandlockResult:
    abi_version: int
    handled_access_fs: int
    rules_added: int


def _syscall_numbers() -> tuple[int, int, int]:
    machine = platform.machine().lower()
    if machine not in {"x86_64", "amd64", "aarch64", "arm64"}:
        raise LandlockUnavailable(f"Landlock syscall numbers are not reviewed for architecture {machine!r}.")
    return (_LANDLOCK_CREATE_RULESET, _LANDLOCK_ADD_RULE, _LANDLOCK_RESTRICT_SELF)


def _syscall(number: int, *arguments: object) -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    call = libc.syscall
    call.restype = ctypes.c_long
    result = call(ctypes.c_long(number), *arguments)
    if result < 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number))
    return int(result)


def apply_process_group_seccomp() -> None:
    """Prevent descendants from escaping the supervised process group."""
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        audit_arch = 0xC000003E
        setpgid_number = 109
        setsid_number = 112
    elif machine in {"aarch64", "arm64"}:
        audit_arch = 0xC00000B7
        setpgid_number = 154
        setsid_number = 157
    else:
        raise LandlockUnavailable(f"Seccomp process-group policy is not reviewed for architecture {machine!r}.")

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(
        ctypes.c_int(_PR_SET_NO_NEW_PRIVS),
        ctypes.c_ulong(1),
        ctypes.c_ulong(0),
        ctypes.c_ulong(0),
        ctypes.c_ulong(0),
    ) != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number))

    instructions = (_SockFilter * 9)(
        _SockFilter(0x20, 0, 0, 4),  # load seccomp_data.arch
        _SockFilter(0x15, 1, 0, audit_arch),  # require the reviewed 64-bit ABI
        _SockFilter(0x06, 0, 0, _SECCOMP_RET_KILL_PROCESS),
        _SockFilter(0x20, 0, 0, 0),  # load seccomp_data.nr
        _SockFilter(0x15, 0, 1, setpgid_number),
        _SockFilter(0x06, 0, 0, _SECCOMP_RET_ERRNO | errno.EPERM),
        _SockFilter(0x15, 0, 1, setsid_number),
        _SockFilter(0x06, 0, 0, _SECCOMP_RET_ERRNO | errno.EPERM),
        _SockFilter(0x06, 0, 0, _SECCOMP_RET_ALLOW),
    )
    program = _SockFprog(
        length=len(instructions),
        filters=ctypes.cast(instructions, ctypes.POINTER(_SockFilter)),
    )
    if libc.prctl(
        ctypes.c_int(_PR_SET_SECCOMP),
        ctypes.c_ulong(_SECCOMP_MODE_FILTER),
        ctypes.byref(program),
        ctypes.c_ulong(0),
        ctypes.c_ulong(0),
    ) != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number))


def query_landlock_abi() -> int:
    create_ruleset, _add_rule, _restrict_self = _syscall_numbers()
    try:
        return _syscall(
            create_ruleset,
            ctypes.c_void_p(),
            ctypes.c_size_t(0),
            ctypes.c_uint(_LANDLOCK_CREATE_RULESET_VERSION),
        )
    except OSError as exc:
        if exc.errno in {errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM}:
            raise LandlockUnavailable("The running kernel does not expose usable Landlock support.") from exc
        raise


def _handled_filesystem_rights(abi_version: int) -> int:
    if type(abi_version) is not int or abi_version < _MIN_ABI or abi_version > _MAX_REVIEWED_ABI:
        raise LandlockUnavailable(
            f"Landlock ABI {abi_version!r} is outside the reviewed supported range "
            f"({_MIN_ABI}..{_MAX_REVIEWED_ABI})."
        )
    rights = (1 << 13) - 1
    rights |= _FS_REFER
    rights |= _FS_TRUNCATE
    if abi_version >= 5:
        rights |= _FS_IOCTL_DEV
    if abi_version >= 9:
        rights |= _FS_RESOLVE_UNIX
    return rights


def _open_directory_chain(path: Path) -> int:
    if not hasattr(os, "O_PATH") or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise LandlockUnavailable("Landlock path rules require O_PATH, O_NOFOLLOW, and O_DIRECTORY support.")
    candidate = Path(path)
    if not candidate.is_absolute() or ".." in candidate.parts or candidate == Path("/"):
        raise ValueError("Landlock paths must be absolute non-root paths without traversal components.")
    descriptor = os.open("/", _PATH | _DIRECTORY_FLAG | _CLOEXEC)
    try:
        for component in candidate.parts[1:]:
            if component in {"", ".", ".."}:
                raise ValueError("Landlock path contains an invalid component.")
            child = os.open(
                component,
                _PATH | _DIRECTORY_FLAG | _NOFOLLOW | _CLOEXEC,
                dir_fd=descriptor,
            )
            os.close(descriptor)
            descriptor = child
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise PermissionError("Landlock path must resolve to a real directory.")
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _canonical_path(path: Path, *, allow_symlinks: bool, require_directory: bool) -> tuple[Path, int]:
    candidate = Path(path)
    if not candidate.is_absolute() or ".." in candidate.parts or candidate == Path("/"):
        raise ValueError("Landlock paths must be absolute non-root paths without traversal components.")
    resolved = candidate.resolve(strict=True)
    if not allow_symlinks and resolved != candidate:
        raise PermissionError("Snapshot and workspace paths must not contain symlink components.")
    if require_directory:
        try:
            descriptor = _open_directory_chain(resolved)
        except NotADirectoryError as exc:
            raise PermissionError("Runtime allowlist entries must be directories.") from exc
    else:
        descriptor = os.open(resolved, _PATH | _CLOEXEC | _NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if require_directory and not stat.S_ISDIR(info.st_mode):
            raise PermissionError("Snapshot, workspace, and runtime paths must be real directories.")
        if not require_directory and not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise PermissionError("Runtime allowlist entries must be regular files or directories.")
        return resolved, descriptor
    except Exception:
        os.close(descriptor)
        raise


def _overlaps(first: Path, second: Path) -> bool:
    return first == second or first in second.parents or second in first.parents


def _add_path_rule(
    ruleset_fd: int,
    path: Path,
    *,
    allowed_access: int,
    allow_symlinks: bool = False,
    require_directory: bool = False,
) -> None:
    _resolved, parent_fd = _canonical_path(
        path,
        allow_symlinks=allow_symlinks,
        require_directory=require_directory,
    )
    try:
        attribute = _PathBeneathAttr(
            allowed_access=allowed_access,
            parent_fd=parent_fd,
        )
        _syscall(
            _syscall_numbers()[1],
            ctypes.c_int(ruleset_fd),
            ctypes.c_int(_LANDLOCK_RULE_PATH_BENEATH),
            ctypes.byref(attribute),
            ctypes.c_uint(0),
        )
    finally:
        os.close(parent_fd)


def _require_single_threaded_process() -> None:
    try:
        task_entries = os.listdir("/proc/self/task")
    except OSError as exc:
        raise LandlockUnavailable("Landlock launcher requires readable /proc/self/task.") from exc
    if len(task_entries) != 1:
        raise PermissionError("Landlock must be applied by a single-threaded launcher process.")


def apply_landlock(
    *,
    snapshot_path: Path,
    workspace_path: Path,
    runtime_paths: Iterable[Path],
    runtime_files: Iterable[Path] = (),
    runtime_executables: Iterable[Path] = (),
    require_workspace_owner: bool = True,
) -> LandlockResult:
    """Restrict the current single-threaded process and all future descendants.

    The snapshot is read/execute-only. The workspace is writable. Runtime paths
    are read/execute-only. All other handled filesystem access is denied.
    Network access is not restricted by this filesystem-only policy.
    """
    if not hasattr(os, "O_PATH") or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise LandlockUnavailable("Landlock path rules require O_PATH, O_NOFOLLOW, and O_DIRECTORY support.")
    _require_single_threaded_process()
    abi_version = query_landlock_abi()
    handled_rights = _handled_filesystem_rights(abi_version)
    create_ruleset, _add_rule, restrict_self = _syscall_numbers()

    snapshot, snapshot_fd = _canonical_path(
        Path(snapshot_path),
        allow_symlinks=False,
        require_directory=True,
    )
    try:
        if os.fstat(snapshot_fd).st_uid != os.geteuid():
            raise PermissionError("Snapshot directory must be owned by the Executor UID.")
    finally:
        os.close(snapshot_fd)
    workspace, workspace_fd = _canonical_path(
        Path(workspace_path),
        allow_symlinks=False,
        require_directory=True,
    )
    try:
        workspace_info = os.fstat(workspace_fd)
        if require_workspace_owner and workspace_info.st_uid != os.geteuid():
            raise PermissionError("Writable workspace must be owned by the Executor UID.")
        if not os.access(workspace, os.W_OK | os.X_OK, effective_ids=True):
            raise PermissionError("Executor must have effective write/traverse access to the workspace.")
    finally:
        os.close(workspace_fd)
    if _overlaps(snapshot, workspace):
        raise ValueError("Snapshot and writable workspace must be separate, non-overlapping directories.")

    canonical_runtime: dict[Path, bool] = {}
    for item in runtime_paths:
        resolved, descriptor = _canonical_path(
            Path(item),
            allow_symlinks=True,
            require_directory=True,
        )
        try:
            is_directory = stat.S_ISDIR(os.fstat(descriptor).st_mode)
        finally:
            os.close(descriptor)
        if _overlaps(resolved, snapshot) or _overlaps(resolved, workspace):
            raise ValueError("Runtime allowlist paths must not overlap the snapshot or workspace.")
        canonical_runtime[resolved] = is_directory
    if not canonical_runtime:
        raise ValueError("At least one explicit runtime directory is required.")

    canonical_runtime_files: set[Path] = set()
    for item in runtime_files:
        resolved, descriptor = _canonical_path(
            Path(item),
            allow_symlinks=True,
            require_directory=False,
        )
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise PermissionError("Runtime file allowlist entries must resolve to regular files.")
        finally:
            os.close(descriptor)
        if _overlaps(resolved, snapshot) or _overlaps(resolved, workspace):
            raise ValueError("Runtime file paths must not overlap the snapshot or workspace.")
        canonical_runtime_files.add(resolved)

    canonical_runtime_executables: set[Path] = set()
    for item in runtime_executables:
        resolved, descriptor = _canonical_path(
            Path(item),
            allow_symlinks=True,
            require_directory=False,
        )
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK, effective_ids=True):
                raise PermissionError("Runtime executable allowlist entries must be executable regular files.")
        finally:
            os.close(descriptor)
        if _overlaps(resolved, snapshot) or _overlaps(resolved, workspace):
            raise ValueError("Runtime executable paths must not overlap the snapshot or workspace.")
        canonical_runtime_executables.add(resolved)

    runtime_paths_sorted = sorted(canonical_runtime, key=lambda item: (len(item.parts), str(item)))
    minimal_runtime: list[tuple[Path, bool]] = []
    for path in runtime_paths_sorted:
        if any(parent == path or parent in path.parents for parent, _is_directory in minimal_runtime):
            continue
        minimal_runtime.append((path, canonical_runtime[path]))

    ruleset_attribute = _RulesetAttr(handled_access_fs=handled_rights)
    ruleset_fd = _syscall(
        create_ruleset,
        ctypes.byref(ruleset_attribute),
        ctypes.c_size_t(ctypes.sizeof(ruleset_attribute)),
        ctypes.c_uint(0),
    )
    rules_added = 0
    try:
        _add_path_rule(
            ruleset_fd,
            snapshot,
            allowed_access=_READ_EXECUTE,
            require_directory=True,
        )
        rules_added += 1
        _add_path_rule(
            ruleset_fd,
            workspace,
            allowed_access=_WORKSPACE_BASE,
            require_directory=True,
        )
        rules_added += 1
        traversal_parents: set[Path] = {
            parent
            for target in (snapshot, workspace)
            for parent in target.parents
            if parent != Path("/")
        }
        for path, _is_directory in minimal_runtime:
            traversal_parents.update(parent for parent in path.parents if parent != Path("/"))
        for path in canonical_runtime_files | canonical_runtime_executables:
            traversal_parents.update(parent for parent in path.parents if parent != Path("/"))
        for parent in sorted(traversal_parents, key=lambda item: (len(item.parts), str(item))):
            _add_path_rule(
                ruleset_fd,
                parent,
                allowed_access=_FS_READ_DIR,
                require_directory=True,
            )
            rules_added += 1
        for path, _is_directory in minimal_runtime:
            _add_path_rule(
                ruleset_fd,
                path,
                allowed_access=_READ_EXECUTE,
                allow_symlinks=False,
                require_directory=True,
            )
            rules_added += 1
        for path in sorted(canonical_runtime_files, key=str):
            _add_path_rule(
                ruleset_fd,
                path,
                allowed_access=_FS_READ_FILE,
                allow_symlinks=False,
                require_directory=False,
            )
            rules_added += 1
        for path in sorted(canonical_runtime_executables, key=str):
            _add_path_rule(
                ruleset_fd,
                path,
                allowed_access=_FS_READ_FILE | _FS_EXECUTE,
                allow_symlinks=False,
                require_directory=False,
            )
            rules_added += 1

        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(
            ctypes.c_int(_PR_SET_NO_NEW_PRIVS),
            ctypes.c_ulong(1),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
        ) != 0:
            error_number = ctypes.get_errno()
            raise OSError(error_number, os.strerror(error_number))
        _syscall(restrict_self, ctypes.c_int(ruleset_fd), ctypes.c_uint(0))
    finally:
        os.close(ruleset_fd)

    return LandlockResult(
        abi_version=abi_version,
        handled_access_fs=handled_rights,
        rules_added=rules_added,
    )
