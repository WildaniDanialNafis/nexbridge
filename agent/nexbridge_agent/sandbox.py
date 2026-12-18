from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path


def cache_directory(project_path: Path) -> Path:
    identity = hashlib.sha256(str(project_path.resolve()).encode("utf-8")).hexdigest()[:20]
    cache_root = Path.home() / ".cache" / "nexbridge"
    for parent in (cache_root.parent, cache_root):
        if parent.is_symlink():
            raise RuntimeError("Direktori induk cache sandbox tidak boleh berupa symlink.")
    cache_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache_root.is_symlink() or not cache_root.is_dir():
        raise RuntimeError("Direktori cache sandbox tidak valid.")
    os.chmod(cache_root, 0o700)
    path = cache_root / identity
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise RuntimeError("Direktori cache sandbox tidak valid.")
    os.chmod(path, 0o700)
    return path.resolve(strict=True)


def _systemd_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_sandbox_command(
    argv: list[str],
    project_path: Path,
    cache_path: Path,
    systemd_run: str | None = None,
) -> list[str]:
    """Build a fail-closed systemd user-scope command for project execution.

    The selected project and a dedicated NexBridge cache are the only writable
    host paths. Network access is intentionally retained for package managers,
    Git, and development servers.
    """
    if not argv or any(not isinstance(part, str) or "\x00" in part for part in argv):
        raise ValueError("Command sandbox menerima argumen proses yang tidak valid.")
    if os.geteuid() == 0:
        raise RuntimeError("NexBridge Agent tidak boleh dijalankan sebagai root.")
    executable = systemd_run or shutil.which("systemd-run")
    if not executable:
        raise RuntimeError("systemd-run tidak tersedia. Eksekusi ditolak karena sandbox OS wajib aktif.")

    project = project_path.resolve(strict=True)
    cache = cache_path.resolve(strict=True)
    if not project.is_dir() or not cache.is_dir():
        raise RuntimeError("Path proyek atau cache sandbox tidak valid.")

    writable_paths = f"ReadWritePaths={_systemd_quote(str(project))} {_systemd_quote(str(cache))}"
    properties = [
        "NoNewPrivileges=yes",
        "PrivateUsers=yes",
        "ProtectSystem=strict",
        writable_paths,
        "PrivateTmp=yes",
        "PrivateDevices=yes",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictRealtime=yes",
        "UMask=0077",
    ]
    command = [executable, "--user", "--scope", "--quiet", "--collect"]
    command.extend(f"--property={value}" for value in properties)
    command.append(f"--working-directory={project}")
    command.extend([
        f"--setenv=XDG_CACHE_HOME={cache / 'xdg'}",
        f"--setenv=npm_config_cache={cache / 'npm'}",
        f"--setenv=PNPM_STORE_DIR={cache / 'pnpm-store'}",
        f"--setenv=YARN_CACHE_FOLDER={cache / 'yarn'}",
        f"--setenv=BUN_INSTALL_CACHE_DIR={cache / 'bun'}",
        "--",
    ])
    command.extend(argv)
    return command
