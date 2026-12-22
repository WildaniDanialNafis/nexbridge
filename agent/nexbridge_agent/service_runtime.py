from __future__ import annotations

import errno
import grp
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import stat
import pwd
from pathlib import Path

_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_UID = re.compile(r"^(?:0|[1-9][0-9]{0,9})$")
_SAFE_SYSTEMD_PATH = re.compile(r"^/[A-Za-z0-9_./-]+$")


def reject_extended_acl(path: Path, label: str) -> None:
    target = Path(path)
    if not hasattr(os, "getxattr"):
        raise RuntimeError("Linux extended ACL inspection is required for protected service paths.")
    for attribute in ("system.posix_acl_access", "system.posix_acl_default"):
        try:
            os.getxattr(target, attribute, follow_symlinks=False)
        except OSError as exc:
            if exc.errno in {errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP}:
                continue
            raise PermissionError(f"Could not verify ACLs for protected {label}.") from exc
        raise PermissionError(f"Protected {label} must not have extended POSIX ACL entries.")


def parse_uid(name: str, value: str) -> int:
    if not isinstance(name, str) or not isinstance(value, str) or not _UID.fullmatch(value) or int(value) > 4_294_967_294:
        raise ValueError(f"{name} must be a canonical non-negative decimal UID.")
    return int(value)


def parse_project_names(value: str) -> frozenset[str]:
    if not isinstance(value, str) or not value:
        raise ValueError("An explicit, non-empty project allowlist is required.")
    names = value.split(",")
    if len(names) > 32:
        raise ValueError("Project allowlist is limited to 32 explicit grants.")
    if any(not item or item != item.strip() for item in names):
        raise ValueError("Project allowlist entries must not be empty or padded.")
    if any(
        not _PROJECT_NAME.fullmatch(name)
        or name in {".", ".."}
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


def require_distinct_project_store_uids(
    *, project_store_uid: int, agent_uid: int, broker_uid: int, executor_uid: int
) -> None:
    values = (project_store_uid, agent_uid, broker_uid, executor_uid)
    if any(type(value) is not int or value <= 0 for value in values):
        raise ValueError("Project Store, Agent, Broker, and Executor must use non-root numeric UIDs.")
    if len(set(values)) != 4:
        raise ValueError("Project Store, Agent, Broker, and Executor UIDs must be distinct.")


def validate_service_identity(role: str, *, expected_uid: int, current_uid: int | None = None) -> None:
    if role not in {"agent", "broker", "executor", "project-store"}:
        raise ValueError("Unknown NexBridge service role.")
    if type(expected_uid) is not int or expected_uid <= 0:
        raise ValueError(f"{role} expected UID must be non-root.")
    actual_uid = os.geteuid() if current_uid is None else current_uid
    if type(actual_uid) is not int or actual_uid == 0 or actual_uid != expected_uid:
        raise PermissionError(f"{role} must run as its explicitly configured non-root UID.")


def validate_named_group_id(name: str, expected_gid: int) -> int:
    try:
        actual_gid = grp.getgrnam(name).gr_gid
    except KeyError as exc:
        raise PermissionError(f"Required system group {name!r} is not provisioned.") from exc
    if type(expected_gid) is not int or actual_gid != expected_gid:
        raise PermissionError(f"Configured GID does not match system group {name!r}.")
    return actual_gid


def validate_account_groups(
    uid: int,
    *,
    required_groups: set[str] | frozenset[str] = frozenset(),
    forbidden_groups: set[str] | frozenset[str] = frozenset(),
) -> frozenset[int]:
    try:
        account = pwd.getpwuid(uid)
        group_entries = grp.getgrall()
        required_ids = {grp.getgrnam(name).gr_gid for name in required_groups}
        forbidden_ids = {grp.getgrnam(name).gr_gid for name in forbidden_groups}
    except KeyError as exc:
        raise PermissionError("Required NexBridge service account/group is not provisioned.") from exc
    except (OSError, OverflowError) as exc:
        raise PermissionError("Could not verify NexBridge service account group membership.") from exc
    if required_ids & forbidden_ids:
        raise ValueError("A service group cannot be both required and forbidden.")
    memberships = {account.pw_gid}
    memberships.update(
        group.gr_gid for group in group_entries if account.pw_name in group.gr_mem
    )
    if not required_ids.issubset(memberships):
        raise PermissionError("Service account is missing a required supplementary group.")
    if forbidden_ids.intersection(memberships):
        raise PermissionError("Service account belongs to a forbidden privilege group.")
    return frozenset(memberships)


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
    if not isinstance(projects, (set, frozenset)) or not projects or len(projects) > 32:
        raise ValueError("An explicit project allowlist of 1–32 grants is required.")
    for name in projects:
        if (
            not isinstance(name, str)
            or not _PROJECT_NAME.fullmatch(name)
            or name in {".", ".."}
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


def validate_agent_project_root(
    root_path: Path,
    projects: set[str] | frozenset[str],
    *,
    expected_owner_uid: int = 0,
    expected_gid: int | None = None,
) -> Path:
    root = validate_project_root(root_path, projects)
    group_id = os.getegid() if expected_gid is None else expected_gid
    root_info = root.stat()
    reject_extended_acl(root, "Agent metadata mirror root")
    if (
        root_info.st_uid != expected_owner_uid
        or root_info.st_gid != group_id
        or stat.S_IMODE(root_info.st_mode) != 0o550
    ):
        raise PermissionError("Agent metadata mirror root must be root-owned, Agent-group-readable, and mode 0550.")
    for name in projects:
        project = root / name
        manifest = project / "package.json"
        project_info = project.stat()
        manifest_info = manifest.stat()
        reject_extended_acl(project, f"Agent metadata project {name!r}")
        reject_extended_acl(manifest, f"Agent metadata manifest {name!r}")
        if (
            project_info.st_uid != expected_owner_uid
            or project_info.st_gid != group_id
            or stat.S_IMODE(project_info.st_mode) != 0o510
        ):
            raise PermissionError(f"Agent metadata project {name!r} must be root-owned, non-listable, and mode 0510.")
        if (
            manifest_info.st_uid != expected_owner_uid
            or manifest_info.st_gid != group_id
            or stat.S_IMODE(manifest_info.st_mode) != 0o440
        ):
            raise PermissionError(f"Agent metadata {name!r}/package.json must be root-owned and mode 0440.")
    return root


def validate_agent_metadata_mount(
    project_root: Path,
    metadata_root: Path,
    *,
    mountinfo_path: Path = Path("/proc/self/mountinfo"),
) -> None:
    target = Path(project_root).resolve(strict=True)
    source = Path(metadata_root).resolve(strict=True)
    try:
        lines = Path(mountinfo_path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise PermissionError("Cannot verify Agent metadata-only bind mount.") from exc
    matching: list[tuple[str, str, set[str]]] = []
    for line in lines:
        try:
            left, _right = line.split(" - ", 1)
            fields = left.split()
            if len(fields) < 6:
                continue
            mount_root = fields[3].replace("\\040", " ").replace("\\134", "\\\\")
            mount_point = fields[4].replace("\\040", " ").replace("\\134", "\\\\")
            if mount_point == str(target):
                matching.append((mount_root, mount_point, set(fields[5].split(","))))
        except ValueError:
            continue
    if not matching:
        raise PermissionError("Agent project path is not a dedicated metadata-only bind mount.")
    mount_root, _mount_point, options = matching[-1]
    if mount_root != str(source) or "ro" not in options:
        raise PermissionError("Agent project path must be a read-only bind mount of the root-owned metadata mirror.")


def load_grant_key(
    path: Path,
    *,
    expected_gid: int,
    expected_owner_uid: int = 0,
) -> bytes:
    key_path = Path(path)
    if not key_path.is_absolute() or key_path.is_symlink():
        raise PermissionError("Grant key path must be absolute and must not be a symlink.")
    parent_path = key_path.parent
    try:
        parent = parent_path.lstat()
        metadata = key_path.lstat()
    except OSError as exc:
        raise PermissionError("Grant key is unavailable.") from exc
    reject_extended_acl(parent_path, "grant-key directory")
    reject_extended_acl(key_path, "grant key")
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_owner_uid
        or parent.st_gid != expected_gid
        or stat.S_IMODE(parent.st_mode) != 0o750
        or parent_path.resolve(strict=True) != parent_path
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
        or any(not isinstance(part, str) or not part or chr(0) in part for part in argv)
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
        "RestrictNamespaces=yes",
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



class ExecutorCommandSandbox:
    """Build fail-closed per-project systemd scopes for untrusted project commands."""

    def __init__(
        self,
        *,
        cache_root: Path,
        inaccessible_paths: list[Path] | tuple[Path, ...],
        systemd_run: str | None = None,
        granted_root: Path | None = None,
        granted_projects: set[str] | frozenset[str] | None = None,
    ) -> None:
        cache_input = Path(cache_root)
        if not cache_input.is_absolute() or cache_input.is_symlink():
            raise ValueError("Executor cache root must be absolute and must not be a symlink.")
        cache_input.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cache_root = cache_input.resolve(strict=True)
        cache_info = self.cache_root.stat()
        reject_extended_acl(self.cache_root, "Executor cache root")
        if (
            not self.cache_root.is_dir()
            or cache_info.st_uid != os.geteuid()
            or stat.S_IMODE(cache_info.st_mode) != 0o700
        ):
            raise PermissionError("Executor cache root must be private and owned by the Executor UID.")
        if not isinstance(inaccessible_paths, (list, tuple)) or not inaccessible_paths:
            raise ValueError("Executor sandbox must hide service authority and state.")
        self.inaccessible_paths = tuple(
            _safe_absolute_path(path, "Inaccessible path") for path in inaccessible_paths
        )
        self.granted_root = None
        self.granted_projects = frozenset()
        if granted_root is not None or granted_projects is not None:
            if granted_root is None or not isinstance(granted_projects, (set, frozenset)) or not granted_projects or len(granted_projects) > 32:
                raise ValueError("Executor sandbox project scope requires both root and a non-empty project allowlist.")
            self.granted_root = Path(granted_root).resolve(strict=True)
            if not self.granted_root.is_dir():
                raise ValueError("Executor sandbox project root must be a directory.")
            if any(
                not isinstance(name, str)
                or not _PROJECT_NAME.fullmatch(name)
                or name in {".", ".."}
                for name in granted_projects
            ):
                raise ValueError("Executor sandbox project allowlist is invalid.")
            self.granted_projects = frozenset(granted_projects)
        self.systemd_run = systemd_run or shutil.which("systemd-run")
        if not isinstance(self.systemd_run, str) or not Path(self.systemd_run).is_absolute():
            raise RuntimeError("systemd-run is required for isolated Executor command execution.")

    def cache_for(self, project_path: Path) -> Path:
        project_input = Path(project_path)
        if project_input.is_symlink():
            raise PermissionError("Executor project path must not be a symlink.")
        project = project_input.resolve(strict=True)
        if self.granted_root is not None and (
            project.parent != self.granted_root or project.name not in self.granted_projects
        ):
            raise PermissionError("Executor sandbox project is outside its explicit grant set.")
        identity = hashlib.sha256(str(project).encode("utf-8")).hexdigest()[:24]
        cache = self.cache_root / identity
        if cache.is_symlink():
            raise PermissionError("Executor project cache must not be a symlink.")
        cache.mkdir(mode=0o700, exist_ok=True)
        if cache.is_symlink():
            raise PermissionError("Executor project cache must not be a symlink.")
        reject_extended_acl(cache, "Executor project cache")
        metadata = cache.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid():
            raise PermissionError("Executor project cache must be an Executor-owned directory.")
        if stat.S_IMODE(metadata.st_mode) != 0o700:
            os.chmod(cache, 0o700)
        return _safe_absolute_path(cache, "Executor project cache")

    def _hidden_paths_for(self, project: Path) -> list[Path]:
        hidden = list(self.inaccessible_paths)
        if self.granted_root is not None:
            for name in self.granted_projects:
                other_project = self.granted_root / name
                if other_project != project:
                    hidden.append(other_project)
                    hidden.append(self.cache_for(other_project))
        return hidden

    def __call__(
        self,
        argv: list[str],
        project_path: Path,
        environment: dict[str, str],
    ) -> list[str]:
        project = Path(project_path).resolve(strict=True)
        cache = self.cache_for(project)
        return build_executor_sandbox_command(
            argv,
            project_path=project,
            cache_path=cache,
            inaccessible_paths=self._hidden_paths_for(project),
            systemd_run=self.systemd_run,
        )

    def verify(self, project_path: Path, *, timeout_seconds: int = 20) -> None:
        project_input = Path(project_path)
        if project_input.is_symlink():
            raise PermissionError("Executor project path must not be a symlink.")
        project = project_input.resolve(strict=True)
        cache = self.cache_for(project)
        hidden = self._hidden_paths_for(project)
        markers: list[Path] = []
        try:
            for directory in hidden:
                if directory.is_dir() and os.access(directory, os.W_OK, effective_ids=True):
                    marker = directory / f".nexbridge-sandbox-{secrets.token_hex(8)}"
                    descriptor = os.open(
                        marker,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL
                        | getattr(os, "O_CLOEXEC", 0)
                        | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                    )
                    markers.append(marker)
                    try:
                        os.write(descriptor, b"nexbridge-sandbox-probe")
                    finally:
                        os.close(descriptor)
            hidden.extend(markers)
            probe = (
                "import os, pathlib, sys\n"
                "project, cache, hidden = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3:]\n"
                "if 'XDG_RUNTIME_DIR' in os.environ or 'DBUS_SESSION_BUS_ADDRESS' in os.environ: raise SystemExit('Executor user-manager bus leaked into command environment')\n"
                "if os.environ.get('HOME') != str(project): raise SystemExit('Executor command HOME is not project-scoped')\n"
                "for base in (project, cache):\n"
                " p = base / '.nexbridge-executor-sandbox-probe'\n"
                " p.write_text('ok', encoding='utf-8'); p.unlink()\n"
                "for name in hidden:\n"
                " try:\n"
                "  if os.path.isdir(name):\n"
                "   if next(os.scandir(name), None) is not None: raise SystemExit('executor sandbox exposed protected directory entries')\n"
                "   continue\n"
                "  fd = os.open(name, os.O_RDONLY | getattr(os, 'O_CLOEXEC', 0))\n"
                "  try: data = os.read(fd, 64)\n"
                "  finally: os.close(fd)\n"
                " except OSError:\n"
                "  continue\n"
                " if data: raise SystemExit('executor sandbox exposed protected service state')\n"
            )
            command = build_executor_sandbox_command(
                [sys.executable, "-c", probe, str(project), str(cache), *map(str, hidden)],
                project_path=project,
                cache_path=cache,
                inaccessible_paths=hidden,
                systemd_run=self.systemd_run,
            )
            environment = {
                "PATH": os.defpath,
                "HOME": str(project),
                "LANG": "C.UTF-8",
            }
            for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
                value = os.environ.get(name)
                if value:
                    environment[name] = value
            try:
                result = subprocess.run(
                    command,
                    cwd=project,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError("Executor systemd sandbox preflight failed.") from exc
            if result.returncode != 0:
                detail = result.stderr.decode("utf-8", errors="replace")[-1000:].strip()
                raise RuntimeError(
                    "Executor systemd sandbox did not enforce project/cache-only writes and protected-path isolation."
                    + (f" {detail}" if detail else "")
                )
        finally:
            for marker in markers:
                marker.unlink(missing_ok=True)



class SystemManagerExecutorSandbox(ExecutorCommandSandbox):
    """Production backend: every command is delegated to the root-owned system-manager helper."""

    def __init__(
        self,
        *,
        cache_root: Path,
        inaccessible_paths: list[Path] | tuple[Path, ...],
        granted_root: Path,
        granted_projects: set[str] | frozenset[str],
        helper_path: Path = Path("/usr/local/libexec/nexbridge-executor-sandbox"),
        sudo_path: Path = Path("/usr/bin/sudo"),
    ) -> None:
        # Keep the common project/cache validation, but never use the user manager.
        super().__init__(
            cache_root=cache_root,
            inaccessible_paths=inaccessible_paths,
            systemd_run="/usr/bin/systemd-run",
            granted_root=granted_root,
            granted_projects=granted_projects,
        )
        self.helper_path = Path(helper_path)
        self.sudo_path = Path(sudo_path)
        for executable, label in ((self.helper_path, "Executor sandbox helper"), (self.sudo_path, "sudo")):
            if not executable.is_absolute() or executable.is_symlink():
                raise ValueError(f"{label} path must be absolute and must not be a symlink.")
            try:
                resolved_executable = executable.resolve(strict=True)
                metadata = resolved_executable.stat()
            except OSError as exc:
                raise PermissionError(f"{label} is unavailable.") from exc
            if (
                resolved_executable != executable
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != 0
                or stat.S_IMODE(metadata.st_mode) & 0o022
                or not os.access(executable, os.X_OK)
            ):
                raise PermissionError(f"{label} must be a root-owned, non-writable executable.")

    def __call__(
        self,
        argv: list[str],
        project_path: Path,
        environment: dict[str, str],
    ) -> list[str]:
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(item, str) or not item or "\\x00" in item for item in argv)
        ):
            raise ValueError("Executor sandbox requires a non-empty, NUL-free argv.")
        project_input = Path(project_path)
        if project_input.is_symlink():
            raise PermissionError("Executor project path must not be a symlink.")
        project = project_input.resolve(strict=True)
        cache = self.cache_for(project)
        hidden = self._hidden_paths_for(project)
        for path in hidden:
            if _overlaps(_safe_absolute_path(path, "Inaccessible path"), project) or _overlaps(
                _safe_absolute_path(path, "Inaccessible path"), cache
            ):
                raise ValueError("Executor sandbox protected paths overlap writable project/cache.")
        # No caller environment or systemd properties cross the privileged boundary.
        return [
            str(self.sudo_path), "-n", str(self.helper_path),
            "--project", str(project), "--cache", str(cache), "--", *argv,
        ]

    def verify(self, project_path: Path, *, timeout_seconds: int = 35) -> None:
        project_input = Path(project_path)
        if project_input.is_symlink():
            raise PermissionError("Executor project path must not be a symlink.")
        project = project_input.resolve(strict=True)
        cache = self.cache_for(project)
        # Materialize and validate sibling caches before the helper hides them.
        self._hidden_paths_for(project)
        command = [
            str(self.sudo_path), "-n", str(self.helper_path),
            "--verify", "--project", str(project), "--cache", str(cache),
        ]
        environment = {"PATH": os.defpath, "HOME": str(project), "LANG": "C.UTF-8"}
        try:
            result = subprocess.run(
                command,
                cwd=project,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Executor system-manager sandbox preflight failed.") from exc
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace")[-1200:].strip()
            raise RuntimeError(
                "Executor system-manager sandbox is unavailable or did not enforce its policy."
                + (f" {detail}" if detail else "")
            )

def load_public_grant_key(
    path: Path,
    *,
    expected_owner_uid: int = 0,
    expected_gid: int = 0,
) -> bytes:
    """Load a root-published Ed25519 public key without following links."""
    key_path = Path(path)
    if not key_path.is_absolute() or key_path.is_symlink():
        raise PermissionError("Grant public key path must be absolute and must not be a symlink.")
    parent_path = key_path.parent
    try:
        parent = parent_path.lstat()
        metadata = key_path.lstat()
    except OSError as exc:
        raise PermissionError("Grant public key is unavailable.") from exc
    reject_extended_acl(parent_path, "grant-public-key directory")
    reject_extended_acl(key_path, "grant public key")
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_owner_uid
        or parent.st_gid != expected_gid
        or stat.S_IMODE(parent.st_mode) != 0o755
        or parent_path.resolve(strict=True) != parent_path
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != expected_owner_uid
        or metadata.st_gid != expected_gid
        or stat.S_IMODE(metadata.st_mode) != 0o644
        or metadata.st_nlink != 1
        or metadata.st_size != 32
    ):
        raise PermissionError("Grant public key ownership or permissions are not secure.")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(key_path, flags)
    except OSError as exc:
        raise PermissionError("Grant public key could not be opened safely.") from exc
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_dev != metadata.st_dev
            or opened.st_ino != metadata.st_ino
            or opened.st_uid != expected_owner_uid
            or opened.st_gid != expected_gid
            or stat.S_IMODE(opened.st_mode) != 0o644
            or opened.st_nlink != 1
            or opened.st_size != 32
        ):
            raise PermissionError("Grant public key changed while opening.")
        data = os.read(descriptor, 33)
        if len(data) != 32:
            raise PermissionError("Ed25519 public key must contain exactly 32 raw bytes.")
        return data
    finally:
        os.close(descriptor)
