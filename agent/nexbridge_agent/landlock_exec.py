from __future__ import annotations

import argparse
import ctypes
import errno
import os
import stat
import sys
from pathlib import Path
from typing import Sequence

_LANDLOCK_CREATE_RULESET = 444
_LANDLOCK_ADD_RULE = 445
_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_MINIMUM_LANDLOCK_ABI = 5

_ACCESS_FS_WRITE_FILE = 1 << 1
_ACCESS_FS_REMOVE_DIR = 1 << 4
_ACCESS_FS_REMOVE_FILE = 1 << 5
_ACCESS_FS_MAKE_CHAR = 1 << 6
_ACCESS_FS_MAKE_DIR = 1 << 7
_ACCESS_FS_MAKE_REG = 1 << 8
_ACCESS_FS_MAKE_SOCK = 1 << 9
_ACCESS_FS_MAKE_FIFO = 1 << 10
_ACCESS_FS_MAKE_BLOCK = 1 << 11
_ACCESS_FS_MAKE_SYM = 1 << 12
_ACCESS_FS_REFER = 1 << 13
_ACCESS_FS_TRUNCATE = 1 << 14
_ACCESS_FS_IOCTL_DEV = 1 << 15
_WRITE_ACCESS = (
    _ACCESS_FS_WRITE_FILE | _ACCESS_FS_REMOVE_DIR | _ACCESS_FS_REMOVE_FILE
    | _ACCESS_FS_MAKE_CHAR | _ACCESS_FS_MAKE_DIR | _ACCESS_FS_MAKE_REG
    | _ACCESS_FS_MAKE_SOCK | _ACCESS_FS_MAKE_FIFO | _ACCESS_FS_MAKE_BLOCK
    | _ACCESS_FS_MAKE_SYM | _ACCESS_FS_REFER | _ACCESS_FS_TRUNCATE
)
_O_PATH = getattr(os, "O_PATH", 0o10000000)
_LIBC = ctypes.CDLL(None, use_errno=True)
_LIBC.syscall.restype = ctypes.c_long
_LIBC.prctl.restype = ctypes.c_int


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
        ("reserved", ctypes.c_uint32),
    ]


def _syscall(number: int, *arguments: object) -> int:
    ctypes.set_errno(0)
    result = _LIBC.syscall(number, *arguments)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return int(result)


def _landlock_abi() -> int:
    try:
        return _syscall(
            _LANDLOCK_CREATE_RULESET, ctypes.c_void_p(), ctypes.c_size_t(0),
            ctypes.c_uint(_LANDLOCK_CREATE_RULESET_VERSION),
        )
    except OSError as exc:
        if exc.errno in {errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL}:
            raise RuntimeError("Kernel tidak menyediakan Landlock filesystem ruleset yang diperlukan.") from exc
        raise RuntimeError("Landlock filesystem ABI tidak dapat diperiksa.") from exc


def _open_directory(path: Path) -> int:
    try:
        descriptor = os.open(path, _O_PATH | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError as exc:
        raise RuntimeError(f"Direktori sandbox tidak dapat dipin dengan aman: {path}") from exc
    if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise RuntimeError(f"Path sandbox bukan direktori: {path}")
    return descriptor


def apply_filesystem_policy(project_path: Path, cache_path: Path) -> int:
    """Deny filesystem writes by default, allowing them only below project/cache."""
    if os.name != "posix" or not sys.platform.startswith("linux"):
        raise RuntimeError("Sandbox Landlock hanya didukung pada Linux.")
    project = project_path.resolve(strict=True)
    cache = cache_path.resolve(strict=True)
    if not project.is_dir() or not cache.is_dir():
        raise RuntimeError("Path proyek atau cache sandbox tidak valid.")
    if project == cache or project in cache.parents or cache in project.parents:
        raise RuntimeError("Path proyek dan cache sandbox tidak boleh saling mencakup.")
    abi = _landlock_abi()
    if abi < _MINIMUM_LANDLOCK_ABI:
        raise RuntimeError(f"Landlock ABI {abi} tidak cukup; ABI {_MINIMUM_LANDLOCK_ABI} atau lebih baru diperlukan.")

    descriptors: list[int] = []
    ruleset_fd = -1
    try:
        project_fd = _open_directory(project)
        descriptors.append(project_fd)
        cache_fd = _open_directory(cache)
        descriptors.append(cache_fd)
        ruleset_attr = _RulesetAttr(handled_access_fs=_WRITE_ACCESS | _ACCESS_FS_IOCTL_DEV)
        ruleset_fd = _syscall(
            _LANDLOCK_CREATE_RULESET, ctypes.byref(ruleset_attr),
            ctypes.sizeof(ruleset_attr), ctypes.c_uint(0),
        )
        for parent_fd in (project_fd, cache_fd):
            path_attr = _PathBeneathAttr(_WRITE_ACCESS, parent_fd, 0)
            _syscall(
                _LANDLOCK_ADD_RULE, ruleset_fd, _LANDLOCK_RULE_PATH_BENEATH,
                ctypes.byref(path_attr), ctypes.c_uint(0),
            )
        ctypes.set_errno(0)
        if _LIBC.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            error = ctypes.get_errno()
            raise RuntimeError(f"PR_SET_NO_NEW_PRIVS gagal: {os.strerror(error)}")
        _syscall(_LANDLOCK_RESTRICT_SELF, ruleset_fd, ctypes.c_uint(0))
    except OSError as exc:
        raise RuntimeError(f"Landlock gagal menerapkan filesystem policy: {exc}") from exc
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
        if ruleset_fd >= 0:
            os.close(ruleset_fd)
    return abi


def _parse_arguments(argv: Sequence[str]) -> tuple[Path, Path, list[str]]:
    parser = argparse.ArgumentParser(description="NexBridge Landlock execution boundary")
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    parsed = parser.parse_args(argv)
    command = list(parsed.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command or any(not isinstance(part, str) or "\x00" in part for part in command):
        raise RuntimeError("Perintah sandbox tidak valid.")
    return parsed.project, parsed.cache, command


def main(argv: Sequence[str] | None = None) -> int:
    try:
        project, cache, command = _parse_arguments(sys.argv[1:] if argv is None else argv)
        apply_filesystem_policy(project, cache)
        environment = os.environ.copy()
        environment.update({
            "TMPDIR": str(cache / "tmp"), "TMP": str(cache / "tmp"),
            "TEMP": str(cache / "tmp"), "XDG_CACHE_HOME": str(cache / "xdg"),
            "npm_config_cache": str(cache / "npm"),
            "PNPM_STORE_DIR": str(cache / "pnpm-store"),
            "YARN_CACHE_FOLDER": str(cache / "yarn"),
            "BUN_INSTALL_CACHE_DIR": str(cache / "bun"),
        })
        os.umask(0o077)
        os.execvpe(command[0], command, environment)
    except Exception as exc:
        print(f"NexBridge Landlock sandbox: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 125
    return 125


if __name__ == "__main__":
    raise SystemExit(main())
