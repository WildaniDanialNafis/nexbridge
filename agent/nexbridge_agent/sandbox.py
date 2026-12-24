from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import signal
import sys
from pathlib import Path


_CACHE_DIRECTORIES = ("tmp", "xdg", "npm", "pnpm-store", "yarn", "bun")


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
    for name in _CACHE_DIRECTORIES:
        child = path / name
        if child.is_symlink():
            raise RuntimeError("Subdirektori cache sandbox tidak boleh berupa symlink.")
        child.mkdir(mode=0o700, exist_ok=True)
        if child.is_symlink() or not child.is_dir():
            raise RuntimeError("Subdirektori cache sandbox tidak valid.")
        os.chmod(child, 0o700)
    return path.resolve(strict=True)


async def verify_sandbox(project_path: Path) -> None:
    """Verify that Landlock enforces the project/cache filesystem write allow-list."""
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
    argv = build_sandbox_command(
        [python, "-c", probe_code, str(project), str(cache), str(blocked_probe)],
        project, cache,
    )
    process = await asyncio.create_subprocess_exec(
        *argv, cwd=str(project), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=15)
    except asyncio.TimeoutError as exc:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
        raise RuntimeError("Preflight sandbox Landlock melewati batas waktu.") from exc
    finally:
        (project / ".nexbridge-sandbox-probe").unlink(missing_ok=True)
        (cache / ".nexbridge-sandbox-probe").unlink(missing_ok=True)
        blocked_probe.unlink(missing_ok=True)

    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace")[-1200:].strip()
        raise RuntimeError(
            "Sandbox Landlock tidak aktif atau tidak dapat membatasi filesystem. "
            "Eksekusi Agent dinonaktifkan. "
            + (detail or f"exit code {process.returncode}")
        )


def build_sandbox_command(
    argv: list[str],
    project_path: Path,
    cache_path: Path,
) -> list[str]:
    """Build a fail-closed Landlock launcher for project-scoped execution."""
    if not argv or any(not isinstance(part, str) or "\x00" in part for part in argv):
        raise ValueError("Command sandbox menerima argumen proses yang tidak valid.")
    if os.geteuid() == 0:
        raise RuntimeError("NexBridge Agent tidak boleh dijalankan sebagai root.")
    project = project_path.resolve(strict=True)
    cache = cache_path.resolve(strict=True)
    if not project.is_dir() or not cache.is_dir():
        raise RuntimeError("Path proyek atau cache sandbox tidak valid.")
    if project == cache or project in cache.parents or cache in project.parents:
        raise RuntimeError("Path proyek dan cache sandbox tidak boleh saling mencakup.")
    launcher = Path(__file__).with_name("landlock_exec.py").resolve(strict=True)
    return [
        sys.executable, str(launcher), "--project", str(project),
        "--cache", str(cache), "--", *argv,
    ]
