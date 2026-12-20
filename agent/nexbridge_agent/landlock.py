from __future__ import annotations

import ctypes
import os
import stat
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


def apply_workspace_landlock(workspace_fd: int) -> int:
    """Confine the current process to one workspace directory; never silently degrade."""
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
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        _syscall(libc, _LANDLOCK_RESTRICT_SELF, ruleset_fd, 0)
    except OSError as exc:
        raise LandlockUnavailable("Could not apply the mandatory workspace Landlock policy.") from exc
    finally:
        os.close(ruleset_fd)
    return abi
