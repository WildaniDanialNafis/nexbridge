from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import shutil
import signal
import sys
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


def new_systemd_unit_name() -> str:
    return f"nexbridge-{secrets.token_hex(12)}.service"


async def stop_sandbox_unit(unit_name: str, timeout: float = 10) -> None:
    if not isinstance(unit_name, str) or not re.fullmatch(r"nexbridge-[a-f0-9]{24}\.service", unit_name):
        raise ValueError("Nama unit sandbox systemd tidak valid.")
    systemctl = shutil.which("systemctl")
    if not systemctl:
        raise RuntimeError("systemctl tidak tersedia; sandbox service tidak dapat dihentikan dengan aman.")
    process = await asyncio.create_subprocess_exec(
        systemctl, "--user", "stop", unit_name,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
        raise RuntimeError("systemctl stop sandbox melewati batas waktu.") from exc
    # Exit status 5 means the transient unit is already unloaded. With
    # systemd-run --wait the client will observe its completed exit shortly.
    if process.returncode not in (0, 5):
        detail = stderr.decode("utf-8", errors="replace")[-1000:].strip()
        raise RuntimeError("Gagal menghentikan sandbox service systemd. " + (detail or f"exit code {process.returncode}"))


async def verify_sandbox(project_path: Path) -> None:
    """Verify that the user manager enforces the filesystem allow-list."""
    project = project_path.resolve(strict=True)
    cache = cache_directory(project)
    python = sys.executable
    blocked_probe = Path.home() / f".nexbridge-sandbox-probe-{secrets.token_hex(8)}"
    probe_code = (
        "from pathlib import Path\n"
        "import sys\n"
        "project, cache, blocked = map(Path, sys.argv[1:])\n"
        "a = project / '.nexbridge-sandbox-probe'\n"
        "b = cache / '.nexbridge-sandbox-probe'\n"
        "a.write_text('ok')\n"
        "b.write_text('ok')\n"
        "try:\n"
        "    blocked.write_text('unexpected')\n"
        "except OSError:\n"
        "    pass\n"
        "else:\n"
        "    blocked.unlink(missing_ok=True)\n"
        "    raise SystemExit('filesystem sandbox allowed a write outside approved paths')\n"
        "finally:\n"
        "    a.unlink(missing_ok=True)\n"
        "    b.unlink(missing_ok=True)\n"
    )
    unit_name = new_systemd_unit_name()
    argv = build_sandbox_command(
        [python, "-c", probe_code, str(project), str(cache), str(blocked_probe)],
        project,
        cache,
        unit_name=unit_name,
    )
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(project),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=15)
    except asyncio.TimeoutError as exc:
        try:
            await stop_sandbox_unit(unit_name)
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        raise RuntimeError("Preflight sandbox systemd melewati batas waktu.") from exc
    finally:
        (project / ".nexbridge-sandbox-probe").unlink(missing_ok=True)
        (cache / ".nexbridge-sandbox-probe").unlink(missing_ok=True)
        blocked_probe.unlink(missing_ok=True)

    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace")[-1200:].strip()
        exit_hints = {
            200: "EXIT_CHDIR: systemd gagal berpindah ke direktori kerja proyek.",
            203: "EXIT_EXEC: executable preflight tidak dapat dijalankan.",
            217: "EXIT_USER: systemd gagal menyiapkan kredensial atau user namespace (PrivateUsers).",
            218: (
                "EXIT_CAPABILITIES: systemd gagal menurunkan atau menerapkan Linux capabilities. "
                "Periksa kebijakan capability/kernel dan journal unit; jangan menonaktifkan "
                "pembatasan sandbox untuk melewati kegagalan ini."
            ),
            219: "EXIT_CGROUP: systemd gagal menyiapkan control group service.",
        }
        hint = exit_hints.get(process.returncode, f"systemd service exit code {process.returncode}")
        diagnostic = detail or hint
        if detail and process.returncode in exit_hints:
            diagnostic = f"{hint} Detail: {detail}"
        raise RuntimeError(
            "Sandbox systemd tidak aktif atau tidak dapat membatasi filesystem. "
            "Eksekusi Agent dinonaktifkan. "
            f"Unit: {unit_name}. {diagnostic} "
            f"Periksa: journalctl --user -b -u {unit_name} --no-pager -n 40"
        )


def _systemd_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_sandbox_command(
    argv: list[str],
    project_path: Path,
    cache_path: Path,
    systemd_run: str | None = None,
    unit_name: str | None = None,
) -> list[str]:
    """Build a fail-closed transient systemd service for project execution.

    The selected project and a dedicated NexBridge cache are the only writable
    host paths. The service runs in its own control group so it can be stopped
    independently from the systemd-run client. Network access is retained for
    package managers, Git, and development servers.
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
    selected_unit = unit_name or new_systemd_unit_name()
    if not isinstance(selected_unit, str) or not re.fullmatch(r"nexbridge-[a-f0-9]{24}\.service", selected_unit):
        raise ValueError("Nama unit sandbox systemd tidak valid.")

    writable_paths = f"ReadWritePaths={_systemd_quote(str(project))} {_systemd_quote(str(cache))}"
    properties = [
        "Type=exec",
        "KillMode=control-group",
        "TimeoutStopSec=5s",
        "SendSIGKILL=yes",
        "Restart=no",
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
    command = [
        executable, "--user", "--quiet", "--wait", "--pipe", "--collect",
        f"--unit={selected_unit}",
    ]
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
