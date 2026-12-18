from __future__ import annotations

import ctypes
import errno
import os
import platform
import stat
from pathlib import Path

# Linux Landlock syscall numbers are stable across x86_64 and aarch64.
_SYSCALLS = {
    "x86_64": (444, 445, 446),
    "aarch64": (444, 445, 446),
}
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
_LANDLOCK_SCOPE_SIGNAL = 1 << 1
_MIN_ABI = 6

_EXECUTE = 1 << 0
_WRITE_FILE = 1 << 1
_READ_FILE = 1 << 2
_READ_DIR = 1 << 3
_REMOVE_DIR = 1 << 4
_REMOVE_FILE = 1 << 5
_MAKE_DIR = 1 << 7
_MAKE_REG = 1 << 8
_MAKE_SYM = 1 << 12
_REFER = 1 << 13
_TRUNCATE = 1 << 14

_READ_EXECUTE = _EXECUTE | _READ_FILE | _READ_DIR
_WORKSPACE_ACCESS = (
    _EXECUTE | _WRITE_FILE | _READ_FILE | _READ_DIR | _REMOVE_DIR
    | _REMOVE_FILE | _MAKE_DIR | _MAKE_REG | _MAKE_SYM | _REFER | _TRUNCATE
)
_HANDLED_FS = (
    _EXECUTE | _WRITE_FILE | _READ_FILE | _READ_DIR | _REMOVE_DIR
    | _REMOVE_FILE | (1 << 6) | _MAKE_DIR | _MAKE_REG | (1 << 9)
    | (1 << 10) | (1 << 11) | _MAKE_SYM | _REFER | _TRUNCATE | (1 << 15)
)
_O_PATH = getattr(os, "O_PATH", 0x200000)


class LandlockError(RuntimeError):
    """The required kernel filesystem sandbox could not be installed."""


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]



class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jt", ctypes.c_uint8),
        ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint16),
        ("filters", ctypes.POINTER(_SockFilter)),
    ]


class _PathBeneathAttr(ctypes.Structure):
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
        ("reserved", ctypes.c_uint32),
    ]


def _libc():
    if platform.system() != "Linux" or platform.machine() not in _SYSCALLS:
        raise LandlockError("Production command execution requires Linux x86_64 or aarch64.")
    return ctypes.CDLL(None, use_errno=True), _SYSCALLS[platform.machine()]


def _syscall(libc, number: int, *arguments) -> int:
    result = libc.syscall(ctypes.c_long(number), *arguments)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return int(result)


def landlock_abi_version() -> int:
    libc, (create_number, _add_number, _restrict_number) = _libc()
    try:
        return _syscall(
            libc,
            create_number,
            ctypes.c_void_p(),
            ctypes.c_size_t(0),
            ctypes.c_uint32(_LANDLOCK_CREATE_RULESET_VERSION),
        )
    except OSError as exc:
        if exc.errno in {errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL}:
            raise LandlockError("The kernel does not provide an enabled Landlock ABI.") from exc
        raise LandlockError("Could not query the Landlock ABI.") from exc


def _open_path(path: Path) -> int:
    resolved = Path(path).resolve(strict=True)
    flags = _O_PATH | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(resolved, flags)
    info = os.fstat(descriptor)
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISCHR(info.st_mode)):
        os.close(descriptor)
        raise LandlockError("A Landlock allowlisted path has an unsupported file type.")
    return descriptor


def _add_path_rule(libc, add_number: int, ruleset_fd: int, path: Path, rights: int) -> None:
    descriptor = _open_path(path)
    try:
        attribute = _PathBeneathAttr(rights, descriptor, 0)
        _syscall(
            libc,
            add_number,
            ctypes.c_int(ruleset_fd),
            ctypes.c_int(_LANDLOCK_RULE_PATH_BENEATH),
            ctypes.byref(attribute),
            ctypes.c_uint32(0),
        )
    except OSError as exc:
        raise LandlockError("Could not add a required Landlock filesystem rule.") from exc
    finally:
        os.close(descriptor)


def apply_execution_landlock(*, snapshot_path: Path, workspace_path: Path) -> int:
    """Restrict the current single-threaded launcher before it execs user code.

    The caller must be a fresh process with close_fds=True. Network access is
    separately disabled by the Executor systemd unit's PrivateNetwork policy.
    """
    abi = landlock_abi_version()
    if abi < _MIN_ABI:
        raise LandlockError(f"Landlock ABI {_MIN_ABI} or newer is required; kernel reports ABI {abi}.")

    snapshot = Path(snapshot_path).resolve(strict=True)
    workspace = Path(workspace_path).resolve(strict=True)
    if snapshot == workspace or not snapshot.is_dir() or not workspace.is_dir():
        raise LandlockError("Snapshot and workspace must be distinct real directories.")

    libc, (create_number, add_number, restrict_number) = _libc()
    attribute = _RulesetAttr(
        handled_access_fs=_HANDLED_FS,
        handled_access_net=0,
        scoped=_LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET | _LANDLOCK_SCOPE_SIGNAL,
    )
    try:
        ruleset_fd = _syscall(
            libc,
            create_number,
            ctypes.byref(attribute),
            ctypes.sizeof(attribute),
            ctypes.c_uint32(0),
        )
    except OSError as exc:
        raise LandlockError("Could not create the required Landlock ruleset.") from exc

    try:
        # Only system runtime files are readable/executable outside the project.
        seen_system_paths: set[Path] = set()
        for system_path in (Path("/usr"), Path("/bin"), Path("/sbin"), Path("/lib"), Path("/lib64")):
            if system_path.exists():
                resolved = system_path.resolve(strict=True)
                if resolved not in seen_system_paths:
                    _add_path_rule(libc, add_number, ruleset_fd, resolved, _READ_EXECUTE)
                    seen_system_paths.add(resolved)
        for system_directory in (Path("/etc/ssl/certs"),):
            if system_directory.exists():
                _add_path_rule(libc, add_number, ruleset_fd, system_directory, _READ_EXECUTE)
        for system_file in (
            Path("/etc/ld.so.cache"),
            Path("/etc/passwd"),
            Path("/etc/group"),
            Path("/etc/nsswitch.conf"),
            Path("/etc/localtime"),
            Path("/dev/urandom"),
        ):
            if system_file.exists():
                _add_path_rule(libc, add_number, ruleset_fd, system_file, _READ_FILE)
        if Path("/dev/null").exists():
            _add_path_rule(libc, add_number, ruleset_fd, Path("/dev/null"), _READ_FILE | _WRITE_FILE)

        _add_path_rule(libc, add_number, ruleset_fd, snapshot, _READ_EXECUTE)
        _add_path_rule(libc, add_number, ruleset_fd, workspace, _WORKSPACE_ACCESS)

        # The workspace-local temp/cache directories are created before launch.
        for child in (workspace / ".tmp", workspace / ".cache", workspace / ".npm"):
            if child.exists():
                _add_path_rule(libc, add_number, ruleset_fd, child, _WORKSPACE_ACCESS)

        # The launcher is a fresh, single-threaded process. Set no_new_privs
        # explicitly, then enforce the complete ruleset with no optional flags.
        try:
            libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
            libc.prctl.restype = ctypes.c_int
            if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error))
            _syscall(libc, restrict_number, ctypes.c_int(ruleset_fd), ctypes.c_uint32(0))
        except OSError as exc:
            raise LandlockError("Could not enforce the Landlock ruleset.") from exc
    finally:
        os.close(ruleset_fd)
    return abi



def apply_no_socket_seccomp() -> None:
    """Deny socket APIs in the command process, including local IPC sockets."""
    machine = platform.machine()
    blocked = {
        "x86_64": (41, 53, 42, 49, 50, 43, 288, 44, 46, 307, 45, 47, 299, 48, 54, 55, 425, 101, 310, 311, 438, 434, 424, 312, 298, 321),
        "aarch64": (198, 199, 203, 200, 201, 202, 242, 206, 211, 269, 207, 212, 243, 210, 208, 209, 425, 117, 270, 271, 438, 434, 424, 272, 241, 280),
    }.get(machine)
    if blocked is None:
        raise LandlockError("No verified seccomp syscall table exists for this architecture.")

    audit_arch = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}[machine]
    instructions: list[_SockFilter] = [
        _SockFilter(0x20, 0, 0, 4),  # seccomp_data.arch
        _SockFilter(0x15, 1, 0, audit_arch),  # kill unknown syscall ABI
        _SockFilter(0x06, 0, 0, 0x80000000),  # SECCOMP_RET_KILL_PROCESS
        _SockFilter(0x20, 0, 0, 0),  # seccomp_data.nr
        _SockFilter(0x35, 0, 1, 0x40000000),  # reject x32 syscall-number aliases
        _SockFilter(0x06, 0, 0, 0x80000000),
    ]
    for syscall_number in blocked:
        instructions.append(_SockFilter(0x15, 0, 1, syscall_number))  # BPF_JMP | BPF_JEQ | BPF_K
        instructions.append(_SockFilter(0x06, 0, 0, 0x00050000 | errno.EPERM))  # BPF_RET | SECCOMP_RET_ERRNO
    instructions.append(_SockFilter(0x06, 0, 0, 0x7FFF0000))  # SECCOMP_RET_ALLOW
    array_type = _SockFilter * len(instructions)
    filters = array_type(*instructions)
    program = _SockFprog(len(instructions), ctypes.cast(filters, ctypes.POINTER(_SockFilter)))
    libc, _numbers = _libc()
    try:
        libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
        libc.prctl.restype = ctypes.c_int
        if libc.prctl(22, 2, ctypes.byref(program), 0, 0) != 0:  # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
    except OSError as exc:
        raise LandlockError("Could not enforce the no-socket seccomp policy.") from exc


def launcher_environment(workspace: Path, *, application_root: Path) -> dict[str, str]:
    workspace = Path(workspace).resolve(strict=True)
    application_root = Path(application_root).resolve(strict=True)
    return {
        "PATH": f"{workspace / 'node_modules' / '.bin'}:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(workspace),
        "TMPDIR": str(workspace / ".tmp"),
        "XDG_CACHE_HOME": str(workspace / ".cache"),
        "npm_config_cache": str(workspace / ".npm"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONNOUSERSITE": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "4",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": "/dev/null",
        "GIT_CONFIG_KEY_1": "core.fsmonitor",
        "GIT_CONFIG_VALUE_1": "false",
        "GIT_CONFIG_KEY_2": "credential.helper",
        "GIT_CONFIG_VALUE_2": "",
        "GIT_CONFIG_KEY_3": "diff.external",
        "GIT_CONFIG_VALUE_3": "",
        "PYTHONPATH": str(application_root),
    }


def launcher_argv(*, snapshot_path: Path, workspace_path: Path, argv: list[str], python: str, application_root: Path) -> list[str]:
    if not isinstance(argv, list) or not argv or any(not isinstance(item, str) or not item or "\x00" in item for item in argv):
        raise ValueError("Sandbox command argv is invalid.")
    return [
        python,
        "-m",
        "nexbridge_agent.sandbox_launcher",
        "--snapshot",
        str(Path(snapshot_path).resolve(strict=True)),
        "--workspace",
        str(Path(workspace_path).resolve(strict=True)),
        "--",
        *argv,
    ]
