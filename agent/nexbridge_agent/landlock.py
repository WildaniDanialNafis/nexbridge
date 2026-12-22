from __future__ import annotations

import ctypes
import os
import stat
from pathlib import Path
from typing import Final

_LANDLOCK_CREATE_RULESET: Final = 444
_LANDLOCK_ADD_RULE: Final = 445
_LANDLOCK_RESTRICT_SELF: Final = 446
_LANDLOCK_CREATE_RULESET_VERSION: Final = 1
_LANDLOCK_RULE_PATH_BENEATH: Final = 1
_PR_SET_NO_NEW_PRIVS: Final = 38

# Linux Landlock filesystem access rights (ABI 1 through 5).
_EXECUTE = 1 << 0
_WRITE_FILE = 1 << 1
_READ_FILE = 1 << 2
_READ_DIR = 1 << 3
_REMOVE_DIR = 1 << 4
_REMOVE_FILE = 1 << 5
_MAKE_CHAR = 1 << 6
_MAKE_DIR = 1 << 7
_MAKE_REG = 1 << 8
_MAKE_SOCK = 1 << 9
_MAKE_FIFO = 1 << 10
_MAKE_BLOCK = 1 << 11
_MAKE_SYM = 1 << 12
_REFER = 1 << 13
_TRUNCATE = 1 << 14
_IOCTL_DEV = 1 << 15

# Python's distro-provided apt integration initializes its configuration
# during interpreter startup. Permit read-only traversal of this exact config
# directory so confined child startup is warning-free without exposing /etc/apt
# for writes or granting access to unrelated host configuration.
_DEFAULT_RUNTIME_PATHS: Final = (
    "/usr",
    "/usr/local",
    "/bin",
    "/lib",
    "/lib64",
    "/etc/ssl",
    "/etc/apt/apt.conf.d",
)

_SAFE_WORKSPACE_RIGHTS: Final = (
    _EXECUTE
    | _WRITE_FILE
    | _READ_FILE
    | _READ_DIR
    | _REMOVE_DIR
    | _REMOVE_FILE
    | _MAKE_DIR
    | _MAKE_REG
    | _MAKE_SOCK
    | _MAKE_FIFO
    | _MAKE_SYM
)


class LandlockUnavailable(RuntimeError):
    """The kernel cannot enforce the required workspace filesystem boundary."""


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
        ("reserved", ctypes.c_uint32),
    ]


def _syscall(libc: ctypes.CDLL, number: int, *arguments: object) -> int:
    result = libc.syscall(number, *arguments)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return int(result)


def landlock_abi() -> int:
    """Return the kernel Landlock ABI or fail closed when unavailable."""
    if os.name != "posix" or not hasattr(os, "O_PATH"):
        raise LandlockUnavailable("Linux Landlock is not available on this platform.")
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        return _syscall(libc, _LANDLOCK_CREATE_RULESET, None, 0, _LANDLOCK_CREATE_RULESET_VERSION)
    except OSError as exc:
        raise LandlockUnavailable("Kernel Landlock ABI query failed.") from exc


def apply_workspace_landlock(
    workspace_fd: int,
    *,
    runtime_paths: tuple[str, ...] = _DEFAULT_RUNTIME_PATHS,
    private_tmp: bool = False,
) -> int:
    """Confine project filesystem access to the workspace plus read-only system runtimes."""
    if type(workspace_fd) is not int or workspace_fd < 0:
        raise ValueError("Workspace descriptor is invalid.")
    info = os.fstat(workspace_fd)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Workspace descriptor must refer to a directory.")

    libc = ctypes.CDLL(None, use_errno=True)
    abi = landlock_abi()
    handled = (1 << 13) - 1
    if abi >= 2:
        handled |= _REFER
    if abi >= 3:
        handled |= _TRUNCATE
    if abi >= 5:
        handled |= _IOCTL_DEV
    allowed = _SAFE_WORKSPACE_RIGHTS
    if abi >= 2:
        allowed |= _REFER
    if abi >= 3:
        allowed |= _TRUNCATE

    attr = _RulesetAttr(handled)
    ruleset_fd = _syscall(
        libc,
        _LANDLOCK_CREATE_RULESET,
        ctypes.byref(attr),
        ctypes.sizeof(attr),
        0,
    )
    try:
        rule = _PathBeneathAttr(allowed, workspace_fd, 0)
        _syscall(
            libc,
            _LANDLOCK_ADD_RULE,
            ruleset_fd,
            _LANDLOCK_RULE_PATH_BENEATH,
            ctypes.byref(rule),
            0,
        )
        if type(private_tmp) is not bool:
            raise ValueError("Private tmp policy flag must be boolean.")
        if private_tmp:
            # The system-manager scope has already mounted a per-unit PrivateTmp.
            # Only that isolated /tmp receives write access outside the workspace.
            tmp_path = Path("/tmp").resolve(strict=True)
            tmp_fd = os.open(
                tmp_path,
                getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_CLOEXEC", 0),
            )
            try:
                tmp_info = os.fstat(tmp_fd)
                if not stat.S_ISDIR(tmp_info.st_mode):
                    raise ValueError("Private tmp must be a directory.")
                tmp_rule = _PathBeneathAttr(allowed, tmp_fd, 0)
                _syscall(
                    libc,
                    _LANDLOCK_ADD_RULE,
                    ruleset_fd,
                    _LANDLOCK_RULE_PATH_BENEATH,
                    ctypes.byref(tmp_rule),
                    0,
                )
            finally:
                os.close(tmp_fd)
        runtime_rights = _EXECUTE | _READ_FILE | _READ_DIR
        seen_runtime_inodes = {(info.st_dev, info.st_ino)}
        runtime_descriptors: list[int] = []
        try:
            for raw_path in runtime_paths:
                if not isinstance(raw_path, str) or not raw_path.startswith("/"):
                    raise ValueError("Runtime allowlist paths must be absolute.")
                try:
                    resolved = Path(raw_path).resolve(strict=True)
                except FileNotFoundError:
                    # Some supported Linux layouts omit optional aliases such
                    # as /lib64. An absent allowlist entry grants no access.
                    continue
                runtime_fd = os.open(
                    resolved,
                    getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_CLOEXEC", 0),
                )
                runtime_info = os.fstat(runtime_fd)
                if not stat.S_ISDIR(runtime_info.st_mode):
                    os.close(runtime_fd)
                    raise ValueError("Runtime allowlist entries must be directories.")
                identity = (runtime_info.st_dev, runtime_info.st_ino)
                if identity in seen_runtime_inodes:
                    os.close(runtime_fd)
                    continue
                seen_runtime_inodes.add(identity)
                runtime_descriptors.append(runtime_fd)
                runtime_rule = _PathBeneathAttr(runtime_rights, runtime_fd, 0)
                _syscall(
                    libc,
                    _LANDLOCK_ADD_RULE,
                    ruleset_fd,
                    _LANDLOCK_RULE_PATH_BENEATH,
                    ctypes.byref(runtime_rule),
                    0,
                )
        finally:
            for runtime_fd in runtime_descriptors:
                os.close(runtime_fd)

        # Git and other trusted runtimes use /dev/null as a safe sink. Grant
        # access to this single device only; the rest of /dev remains denied.
        null_path = Path("/dev/null")
        if null_path.exists() and stat.S_ISCHR(null_path.stat().st_mode):
            null_fd = os.open(
                null_path,
                getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_CLOEXEC", 0),
            )
            try:
                null_rule = _PathBeneathAttr(_READ_FILE | _WRITE_FILE, null_fd, 0)
                _syscall(
                    libc,
                    _LANDLOCK_ADD_RULE,
                    ruleset_fd,
                    _LANDLOCK_RULE_PATH_BENEATH,
                    ctypes.byref(null_rule),
                    0,
                )
            finally:
                os.close(null_fd)

        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        _syscall(libc, _LANDLOCK_RESTRICT_SELF, ruleset_fd, 0)
    except OSError as exc:
        raise LandlockUnavailable("Could not apply the mandatory workspace Landlock policy.") from exc
    finally:
        os.close(ruleset_fd)
    return abi
