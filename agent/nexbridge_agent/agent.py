from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .approval import LocalApprovalGate
from .audit import AuditLog
from .sandbox import build_sandbox_command, cache_directory, verify_sandbox
from .runtime_guard import validate_execution_target
from .broker_service import request_execution, request_process_rpc
from .service_runtime import parse_project_names, parse_uid, require_distinct_service_uids, validate_account_groups, validate_agent_metadata_mount, validate_agent_project_root, validate_named_group_id, validate_service_identity

try:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, InvalidStatus
except ImportError:  # Unit tests for local filesystem/process logic need no network package.
    connect = None

    class ConnectionClosed(Exception):
        pass

    class InvalidStatus(Exception):
        pass

NAME_PATTERN = re.compile(r"^[a-zA-Z0-9._ -]{1,64}$")
SCRIPT_PATTERN = re.compile(r"^[a-zA-Z0-9:_-]{1,80}$")
ALLOWED_MESSAGES = {
    "list_folders", "create_folder", "list_projects", "list_processes",
    "run_script", "stop_process", "restart_process",
    "git_status", "git_action", "run_terminal_command", "run_shell_script",
}
MAX_ACTIVE_PROCESSES = 8
MAX_PROCESS_LOG_REPLAY = 8
MAX_PROCESS_HISTORY = 40
MAX_LOG_LINE = 3000
MAX_ONE_SHOT_OUTPUT_CHARS = 48 * 1024
MAX_ONE_SHOT_LINES = 100
MAX_TERMINAL_COMMAND = 1000
MAX_SHELL_SCRIPT = 16000
TERMINAL_COMMANDS = {"git", "npm", "pnpm", "yarn", "bun", "node", "python", "python3", "pip", "pip3", "ls", "pwd", "cat", "head", "tail", "grep"}
GIT_SUBCOMMANDS = {"status", "diff", "log", "branch", "remote", "fetch", "pull", "push", "add", "commit", "switch"}
GIT_MUTATING = {"fetch", "pull", "push", "add", "commit", "switch"}


def allowed_directory(execution_mode: str = "development") -> Path:
    if execution_mode == "production":
        configured = os.environ.get("NEXBRIDGE_PROJECT_ROOT", "").strip()
        if not configured:
            raise RuntimeError("Production Agent requires an explicit NEXBRIDGE_PROJECT_ROOT outside the owner home.")
        path = Path(configured)
        if not path.is_absolute() or path.is_symlink():
            raise RuntimeError("NEXBRIDGE_PROJECT_ROOT must be an absolute, non-symlink path.")
        resolved = path.resolve(strict=True)
        if not resolved.is_dir():
            raise RuntimeError("NEXBRIDGE_PROJECT_ROOT must be a directory.")
        return resolved
    path = (Path.home() / "Downloads").resolve(strict=True)
    if not path.is_dir():
        raise RuntimeError(f"Allowed path is not a directory: {path}")
    return path


def list_folders(root: Path) -> list[dict[str, str]]:
    return [
        {"name": item.name}
        for item in sorted(root.iterdir(), key=lambda entry: entry.name.casefold())
        if item.is_dir() and not item.is_symlink()
    ]


def create_folder(root: Path, name: str) -> Path:
    if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name) or name in {".", ".."}:
        raise ValueError("Nama folder harus 1–64 karakter: huruf, angka, titik, spasi, _ atau -.")
    target = (root / name).resolve(strict=False)
    if target.parent != root or target == root:
        raise ValueError("Path folder berada di luar direktori yang diizinkan.")
    target.mkdir(mode=0o755, exist_ok=False)
    return target


def project_directory(root: Path, project_name: str) -> Path:
    if not isinstance(project_name, str) or not project_name or project_name in {".", ".."}:
        raise ValueError("Nama proyek tidak valid.")
    if "/" in project_name or "\\" in project_name or "\x00" in project_name:
        raise ValueError("Proyek harus berupa folder langsung di ~/Downloads.")
    candidate = root / project_name
    if candidate.is_symlink() or not candidate.is_dir():
        raise ValueError("Folder proyek tidak ditemukan atau tidak diizinkan.")
    resolved = candidate.resolve(strict=True)
    if resolved.parent != root:
        raise ValueError("Proyek harus berada langsung di ~/Downloads.")
    package_file = resolved / "package.json"
    if package_file.is_symlink() or not package_file.is_file():
        raise ValueError("package.json tidak ditemukan pada proyek ini.")
    return resolved


def read_package(project_path: Path) -> dict:
    package_file = project_path / "package.json"
    if package_file.is_symlink() or not package_file.is_file():
        raise ValueError("package.json tidak ditemukan.")
    try:
        package = json.loads(package_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"package.json tidak valid: {exc}") from exc
    if not isinstance(package, dict):
        raise ValueError("Format package.json tidak valid.")
    return package


def detect_package_manager(project_path: Path, package: dict | None = None) -> str:
    if (project_path / "bun.lockb").exists() or (project_path / "bun.lock").exists():
        return "bun"
    if (project_path / "pnpm-lock.yaml").exists():
        return "pnpm"
    if (project_path / "yarn.lock").exists():
        return "yarn"
    declared = package.get("packageManager", "") if isinstance(package, dict) else ""
    if isinstance(declared, str):
        manager = declared.split("@", 1)[0]
        if manager in {"npm", "pnpm", "yarn", "bun"}:
            return manager
    return "npm"


def detect_framework(package: dict) -> str:
    deps: dict[str, str] = {}
    for key in ("dependencies", "devDependencies"):
        value = package.get(key, {})
        if isinstance(value, dict):
            deps.update({str(name): str(version) for name, version in value.items()})
    if "next" in deps:
        return "Next.js"
    if "vite" in deps:
        return "Vite"
    if "nuxt" in deps:
        return "Nuxt"
    if "@angular/core" in deps:
        return "Angular"
    if "react-scripts" in deps:
        return "Create React App"
    if "astro" in deps:
        return "Astro"
    return "Node.js"


def list_projects(root: Path) -> list[dict]:
    projects: list[dict] = []
    for item in sorted(root.iterdir(), key=lambda entry: entry.name.casefold()):
        if item.is_symlink() or not item.is_dir():
            continue
        package_file = item / "package.json"
        if package_file.is_symlink() or not package_file.is_file():
            continue
        try:
            package = read_package(item.resolve(strict=True))
        except (OSError, ValueError):
            continue
        raw_scripts = package.get("scripts", {})
        scripts = []
        if isinstance(raw_scripts, dict):
            for name, command in raw_scripts.items():
                if isinstance(name, str) and SCRIPT_PATTERN.fullmatch(name) and isinstance(command, str):
                    scripts.append({"name": name, "command": command[:240]})
        projects.append({
            "name": item.name,
            "package_name": str(package.get("name") or item.name)[:120],
            "framework": detect_framework(package),
            "package_manager": detect_package_manager(item, package),
            "dependencies_installed": (item / "node_modules").is_dir(),
            "scripts": scripts,
        })
    return projects


def build_script_command(manager: str, script_name: str) -> list[str]:
    if manager not in {"npm", "pnpm", "yarn", "bun"}:
        raise ValueError("Package manager tidak didukung.")
    if not isinstance(script_name, str) or not SCRIPT_PATTERN.fullmatch(script_name):
        raise ValueError("Nama script tidak valid.")
    executable = shutil.which(manager)
    if not executable:
        raise ValueError(f"Package manager '{manager}' belum terpasang di laptop.")
    if manager == "yarn":
        return [executable, "run", script_name]
    if manager == "bun":
        return [executable, "run", script_name]
    return [executable, "run", script_name]


def parse_terminal_command(command: str) -> tuple[list[str], str, bool]:
    """Parse one safe, non-shell command for a project-scoped command console.

    Shell syntax, chaining, expansions, redirects, absolute paths and parent
    traversal are rejected. Commands are always launched with shell=False.
    """
    if not isinstance(command, str) or not command.strip() or len(command) > MAX_TERMINAL_COMMAND:
        raise ValueError("Perintah kosong atau melebihi 1000 karakter.")
    if any(ch in command for ch in "\n\r;&|<>`$()"):
        raise ValueError("Command Console menerima satu perintah tanpa pipe, redirect, chaining, atau ekspansi shell.")
    try:
        argv = shlex.split(command, posix=True)
    except ValueError as exc:
        raise ValueError(f"Format command tidak valid: {exc}") from exc
    if not argv or len(argv) > 32:
        raise ValueError("Format command tidak valid atau argumen terlalu banyak.")
    executable = Path(argv[0]).name
    if executable not in TERMINAL_COMMANDS:
        raise ValueError(f"Command '{executable}' tidak diizinkan di Command Console.")
    if any("\x00" in token for token in argv):
        raise ValueError("Argumen command tidak valid.")
    for token in argv[1:]:
        if token.startswith(("/", "~")) or any(part == ".." for part in token.replace("\\", "/").split("/")):
            raise ValueError("Path absolut dan parent traversal tidak diizinkan di Command Console.")
        if any(ch in token for ch in "\n\r;&|<>`$"):
            raise ValueError("Karakter shell tidak diizinkan.")

    mutating = False
    if executable == "git":
        if len(argv) < 2 or argv[1] not in GIT_SUBCOMMANDS:
            raise ValueError("Git command yang diizinkan: status, diff, log, branch, remote -v, fetch, pull, push, add, commit, switch, checkout, tag.")
        sub = argv[1]
        args = argv[2:]
        if any(arg in {"--force", "-f", "--hard", "--delete", "-D", "-C", "--git-dir", "--work-tree", "--config-env", "--output", "--upload-pack", "--receive-pack"} or arg.startswith("-c") for arg in args):
            raise ValueError("Opsi Git berisiko tinggi tidak diizinkan melalui Command Console.")
        if sub == "status" and any(arg not in {"--short", "-s", "--branch", "-b", "-sb", "--porcelain", "--porcelain=v1", "--untracked-files=no"} for arg in args):
            raise ValueError("Opsi git status tidak diizinkan.")
        if sub == "diff" and any(arg not in {"--stat", "--name-only", "--cached", "--color=never", "--no-color"} for arg in args):
            raise ValueError("Command Console hanya mengizinkan git diff --stat/--name-only.")
        if sub == "log":
            index = 0
            while index < len(args):
                arg = args[index]
                if arg in {"--oneline", "--decorate", "--graph", "--no-color"}:
                    index += 1
                elif arg in {"-n", "--max-count"} and index + 1 < len(args) and args[index + 1].isdigit() and int(args[index + 1]) <= 100:
                    index += 2
                else:
                    raise ValueError("Opsi git log tidak diizinkan.")
        if sub == "remote" and args not in ([], ["-v"]):
            raise ValueError("Command Console hanya mengizinkan 'git remote -v'.")
        if sub == "branch" and any(arg not in {"-a", "-vv", "--show-current", "-r"} for arg in args):
            raise ValueError("Opsi git branch tidak diizinkan.")
        if sub == "fetch" and args not in ([], ["origin"], ["--prune", "origin"]):
            raise ValueError("Gunakan git fetch [--prune] [origin].")
        if sub == "pull":
            valid_pull = args in ([], ["origin"])
            if len(args) == 2 and args[0] == "origin" and not args[1].startswith("-") and re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", args[1]) and ".." not in args[1].split("/"):
                valid_pull = True
            if not valid_pull:
                raise ValueError("Gunakan git pull [origin [branch]]. Pull Command Console selalu fast-forward-only.")
            argv.insert(2, "--ff-only")
        if sub == "push":
            valid_push = args in ([], ["origin"])
            if len(args) == 2 and args[0] == "origin" and not args[1].startswith("-") and re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", args[1]) and ".." not in args[1].split("/"):
                valid_push = True
            if not valid_push:
                raise ValueError("Gunakan git push [origin [branch]] tanpa force push.")
        if sub == "add" and (not args or any(arg != "--all" and (arg.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/-]{1,180}", arg) or ".." in arg.split("/")) for arg in args)):
            raise ValueError("Gunakan git add --all atau path relatif di dalam proyek.")
        if sub == "commit" and (len(args) != 2 or args[0] != "-m" or not args[1].strip() or len(args[1]) > 160):
            raise ValueError("Gunakan format: git commit -m \"pesan commit\".")
        if sub == "switch" and (len(args) != 1 or args[0].startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", args[0]) or ".." in args[0].split("/")):
            raise ValueError("Gunakan git switch <nama-branch>.")
        if sub in GIT_MUTATING:
            mutating = True
    elif executable in {"npm", "pnpm", "yarn", "bun"}:
        if len(argv) < 2:
            raise ValueError("Perintah package manager belum lengkap.")
        sub = argv[1]
        allowed = {"run", "install", "ci", "test", "audit", "outdated", "list", "--version", "-v"}
        if sub not in allowed:
            raise ValueError(f"Subcommand {executable} {sub} tidak diizinkan.")
        if sub == "run" and (len(argv) < 3 or not SCRIPT_PATTERN.fullmatch(argv[2])):
            raise ValueError("Gunakan format: npm run <nama-script>.")
        if sub != "run" and len(argv) > 2:
            raise ValueError(f"Argumen tambahan untuk {executable} {sub} tidak diizinkan melalui Command Console.")
        mutating = sub in {"run", "install", "ci", "test"}
    elif executable in {"node", "python", "python3", "pip", "pip3"}:
        if len(argv) == 1:
            raise ValueError("Command membutuhkan argumen.")
        # Executing arbitrary source files or package installers is broader than
        # the initial command-console scope; allow version and read-only info only.
        if argv[1] not in {"--version", "-v", "--help", "--version-info"}:
            raise ValueError(f"{executable} hanya diizinkan untuk pemeriksaan versi di Command Console.")
    elif executable in {"cat", "head", "tail", "grep"}:
        if len(argv) < 2:
            raise ValueError(f"{executable} membutuhkan target di dalam proyek.")
    elif executable == "ls":
        if len(argv) > 5:
            raise ValueError("Terlalu banyak argumen untuk ls.")

    resolved = shutil.which(executable)
    if not resolved:
        raise ValueError(f"Command '{executable}' belum terpasang di laptop.")
    argv[0] = resolved
    return argv, command.strip(), mutating


def normalize_pasted_shell_script(script: str) -> str:
    """Normalize common copy/paste wrappers without changing shell semantics.

    Accepts a plain multi-line Bash script, a fenced Markdown code block, or
    copied terminal lines prefixed with a familiar `user@host:path$` prompt.
    The resulting string is intentionally passed to Bash as one script.
    """
    if not isinstance(script, str) or not script.strip():
        raise ValueError("Tempelkan perintah Bash terlebih dahulu.")
    if len(script) > MAX_SHELL_SCRIPT:
        raise ValueError(f"Script terlalu panjang. Batasnya {MAX_SHELL_SCRIPT} karakter.")
    if "\x00" in script:
        raise ValueError("Script mengandung karakter NUL yang tidak valid.")

    normalized = script.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = normalized.split("\n")
    if len(lines) >= 2 and re.fullmatch(r"```(?:bash|sh|shell)?", lines[0].strip(), re.IGNORECASE) and lines[-1].strip() == "```":
        lines = lines[1:-1]

    prompt_pattern = re.compile(r"^\s*[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:[^\n$#]*[$#]\s?")
    cleaned: list[str] = []
    for line in lines:
        cleaned.append(prompt_pattern.sub("", line, count=1))
    result = "\n".join(cleaned).strip()
    if not result:
        raise ValueError("Tidak ada perintah yang dapat dijalankan setelah membersihkan prompt terminal.")
    return result


def is_git_repository(project_path: Path) -> bool:
    git_marker = project_path / ".git"
    return (git_marker.is_dir() or git_marker.is_file()) and not git_marker.is_symlink()


def _sanitize_remote(value: str) -> str:
    # Avoid exposing embedded HTTP credentials in dashboard status.
    return re.sub(r"(https?://)[^/@]+@", r"\1***@", value)


def build_relay_headers(
    agent_token: str,
    access_client_id: str = "",
    access_client_secret: str = "",
    access_required: bool = False,
) -> dict[str, str]:
    if not agent_token:
        raise ValueError("NEXBRIDGE_AGENT_TOKEN belum dikonfigurasi.")
    if bool(access_client_id) != bool(access_client_secret):
        raise ValueError("NEXBRIDGE_ACCESS_CLIENT_ID dan NEXBRIDGE_ACCESS_CLIENT_SECRET harus diisi berpasangan.")
    if access_required and not access_client_id:
        raise ValueError("Cloudflare Access diwajibkan tetapi Service Token ID/Secret belum dikonfigurasi di agent/.env.")
    headers = {"Authorization": f"Bearer {agent_token}"}
    if access_client_id and access_client_secret:
        headers["CF-Access-Client-Id"] = access_client_id
        headers["CF-Access-Client-Secret"] = access_client_secret
    return headers



@dataclass
class RemoteManagedProcess:
    process_id: str
    project: str
    script: str
    package_manager: str
    command: str
    kind: str
    argv: list[str]
    cwd: str
    pid: int | None
    started_at: str
    raw_command: str | None = None
    status: str = "running"
    exit_code: int | None = None
    output: deque[str] = field(default_factory=lambda: deque(maxlen=100))
    sequence: int = 0
    poller: asyncio.Task | None = None
    operator_email: str | None = None

    def public(self) -> dict:
        return {
            "process_id": self.process_id, "project": self.project,
            "script": self.script, "package_manager": self.package_manager,
            "kind": self.kind, "command": self.command, "cwd": self.cwd,
            "pid": self.pid, "started_at": self.started_at,
            "status": self.status, "exit_code": self.exit_code,
        }


@dataclass
class ManagedProcess:
    process_id: str
    project: str
    script: str
    package_manager: str
    command: str
    kind: str
    argv: list[str]
    raw_command: str | None
    cwd: str
    process: asyncio.subprocess.Process
    started_at: str
    status: str = "running"
    exit_code: int | None = None
    output: deque[str] = field(default_factory=lambda: deque(maxlen=100))
    watcher: asyncio.Task | None = None
    stop_requested: bool = False
    operator_email: str | None = None

    def public(self) -> dict:
        return {
            "process_id": self.process_id,
            "project": self.project,
            "script": self.script,
            "package_manager": self.package_manager,
            "kind": self.kind,
            "command": self.command,
            "cwd": self.cwd,
            "pid": self.process.pid,
            "started_at": self.started_at,
            "status": self.status,
            "exit_code": self.exit_code,
        }


class ProcessManager:
    def __init__(
        self,
        root: Path,
        audit_log: AuditLog | None = None,
        require_local_approval: bool = True,
        sandbox_required: bool = True,
        execution_mode: str = "production",
        broker_socket_name: str | None = None,
        broker_uid: int | None = None,
        broker_projects: set[str] | None = None,
    ):
        if execution_mode not in {"development", "staging", "production"}:
            raise ValueError("execution_mode must be 'development', 'staging', or 'production'.")
        self.root = root
        self.websocket = None
        self.processes: dict[str, ManagedProcess] = {}
        self.audit_log = audit_log
        self.require_local_approval = require_local_approval
        self.sandbox_required = sandbox_required
        self.execution_mode = execution_mode
        self.broker_socket_name = broker_socket_name
        self.broker_uid = broker_uid
        if broker_projects is not None and any(
            not isinstance(name, str) or not NAME_PATTERN.fullmatch(name) or name in {".", ".."}
            for name in broker_projects
        ):
            raise ValueError("Broker project allowlist contains an invalid project name.")
        self.broker_projects = frozenset(broker_projects or ())
        self.remote_processes: dict[str, RemoteManagedProcess] = {}
        self.approval_gate = LocalApprovalGate()

    def _assert_direct_execution_allowed(self) -> None:
        if self.execution_mode not in {"development", "staging"}:
            raise RuntimeError(
                "Direct Agent subprocess execution is disabled outside development/staging. "
                "Production commands must be routed through the isolated Broker/Executor."
            )

    def _audit(self, event: str, **fields) -> None:
        if self.audit_log is not None:
            self.audit_log.record(event, **fields)


    async def _request_remote_process(self, *, action: str, project: str,
        request_id: str | None = None, process_id: str | None = None,
        argv: list[str] | None = None, after_sequence: int | None = None,
        operator_email: str | None = None) -> dict:
        if (not isinstance(self.broker_socket_name, str) or not self.broker_socket_name
            or type(self.broker_uid) is not int or self.broker_uid < 0):
            raise RuntimeError("Production mode requires an explicitly configured isolated Broker/Executor socket and Broker UID.")
        result = await request_process_rpc(
            socket_name=self.broker_socket_name, broker_uid=self.broker_uid,
            action=action, request_id=request_id or secrets.token_urlsafe(18),
            project=project, argv=argv, process_id=process_id,
            after_sequence=after_sequence, operator_email=operator_email,
        )
        if not isinstance(result, dict) or result.get("ok") is not True:
            error = result.get("error", "Broker process RPC failed") if isinstance(result, dict) else "Invalid Broker response"
            raise RuntimeError(f"Isolated Broker/Executor rejected {action}: {error}")
        return result


    async def _request_remote_execution(
        self, *, project: str, operation: str, argv: list[str],
        request_id: str | None = None, operator_email: str | None = None,
    ) -> dict:
        if (not isinstance(self.broker_socket_name, str) or not self.broker_socket_name
            or type(self.broker_uid) is not int or self.broker_uid < 0):
            raise RuntimeError("Production mode requires an explicitly configured isolated Broker/Executor socket and Broker UID.")
        effective_request_id = request_id or secrets.token_urlsafe(18)
        result = await request_execution(
            socket_name=self.broker_socket_name, broker_uid=self.broker_uid,
            request_id=effective_request_id, project=project, operation=operation,
            argv=argv, operator_email=operator_email,
        )
        if not isinstance(result, dict) or type(result.get("exit_code")) is not int:
            error = result.get("error", "Broker one-shot execution failed") if isinstance(result, dict) else "Invalid Broker response"
            raise RuntimeError(f"Isolated Broker/Executor rejected {operation}: {error}")
        return result

    async def _run_remote_one_shot(
        self, *, project: str, operation: str, argv: list[str], command: str,
        kind: str, script: str, package_manager: str, raw_command: str,
        request_id: str | None, operator_email: str | None,
    ) -> RemoteManagedProcess:
        effective_request_id = request_id or secrets.token_urlsafe(18)
        path = project_directory(self.root, project)
        self._audit("isolated_execution_requested", request_id=effective_request_id,
            project=project, operation=operation, kind=kind, operator_email=operator_email)
        result = await self._request_remote_execution(
            project=project, operation=operation, argv=argv,
            request_id=effective_request_id, operator_email=operator_email,
        )
        process_id = "oneshot_" + secrets.token_urlsafe(18)
        record = RemoteManagedProcess(
            process_id=process_id, project=project, script=script,
            package_manager=package_manager, command=command, kind=kind,
            argv=argv, cwd=str(path), pid=None,
            started_at=datetime.now(timezone.utc).isoformat(),
            raw_command=raw_command, status="running", operator_email=operator_email,
        )
        self.remote_processes[process_id] = record
        self._trim_remote_history()
        await self.send({"type": "process_started", "request_id": effective_request_id, **record.public()})
        output = result.get("output", "")
        if isinstance(output, str):
            lines = output[-MAX_ONE_SHOT_OUTPUT_CHARS:].splitlines()
            if len(lines) > MAX_ONE_SHOT_LINES:
                lines = lines[-MAX_ONE_SHOT_LINES:]
                await self.send({
                    "type": "process_log", "process_id": process_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "line": "… [output truncated; showing the last 100 lines]",
                })
            for line in lines:
                clean_line = line[:MAX_LOG_LINE]
                record.output.append(clean_line)
                await self.send({
                    "type": "process_log", "process_id": process_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(), "line": clean_line,
                })
        exit_code = result["exit_code"]
        record.exit_code = exit_code
        record.status = "completed" if result.get("ok") is True and result.get("timed_out") is not True else "failed"
        self._audit("isolated_execution_finished", request_id=effective_request_id,
            process_id=process_id, project=project, operation=operation,
            status=record.status, exit_code=exit_code, operator_email=operator_email)
        await self.send({
            "type": "process_exit", "process_id": process_id,
            "exit_code": exit_code, "status": record.status,
        })
        return record

    def _trim_remote_history(self) -> None:
        if len(self.remote_processes) <= MAX_PROCESS_HISTORY:
            return
        completed = sorted(
            (item for item in self.remote_processes.values() if item.status not in {"running", "stopping"}),
            key=lambda item: item.started_at,
        )
        for record in completed[:max(0, len(self.remote_processes) - MAX_PROCESS_HISTORY)]:
            self.remote_processes.pop(record.process_id, None)

    async def _poll_remote_process(self, record: RemoteManagedProcess) -> None:
        failures = 0
        while record.status in {"running", "stopping"}:
            try:
                result = await self._request_remote_process(
                    action="read", project=record.project,
                    process_id=record.process_id, after_sequence=record.sequence,
                )
                failures = 0
                for item in result.get("lines", []):
                    if not isinstance(item, dict):
                        continue
                    sequence, line = item.get("sequence"), item.get("line")
                    if type(sequence) is int and sequence > record.sequence and isinstance(line, str):
                        record.sequence = sequence
                        clean_line = line[:MAX_LOG_LINE]
                        record.output.append(clean_line)
                        await self.send({"type": "process_log", "process_id": record.process_id,
                            "timestamp": datetime.now(timezone.utc).isoformat(), "line": clean_line})
                status = result.get("status")
                if not isinstance(status, str) or status not in {"running", "stopping", "completed", "failed", "stopped"}:
                    raise ValueError("Executor returned an invalid process status.")
                record.status = status
                exit_code = result.get("exit_code")
                record.exit_code = exit_code if type(exit_code) is int else None
                if record.status not in {"running", "stopping"}:
                    await self.send({"type": "process_exit", "process_id": record.process_id,
                        "exit_code": record.exit_code, "status": record.status})
                    return
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                failures += 1
                if failures >= 3:
                    await self.send({"type": "error", "request_id": None,
                        "message": f"Status proses terisolasi tidak dapat diperbarui: {type(exc).__name__}"})
                    return
            await asyncio.sleep(0.5 if failures == 0 else min(2.0, failures * 0.5))

    async def _start_remote_script(self, project: str, script: str, argv: list[str],
        manager: str, request_id: str | None, operator_email: str | None) -> RemoteManagedProcess:
        self._audit("isolated_process_start_requested", request_id=request_id, project=project,
            script=script, package_manager=manager, operator_email=operator_email)
        result = await self._request_remote_process(action="start", project=project,
            request_id=request_id, argv=argv, operator_email=operator_email)
        process_id = result.get("process_id")
        if not isinstance(process_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", process_id):
            raise RuntimeError("Isolated Executor returned an invalid process ID.")
        status = result.get("status", "running")
        if not isinstance(status, str) or status not in {"running", "stopping", "completed", "failed", "stopped"}:
            raise RuntimeError("Isolated Executor returned an invalid process status.")
        exit_code = result.get("exit_code")
        path = project_directory(self.root, project)
        record = RemoteManagedProcess(process_id=process_id, project=project, script=script,
            package_manager=manager, command=f"{manager} run {script}", kind="script",
            argv=argv, cwd=str(path), pid=result.get("pid") if type(result.get("pid")) is int else None,
            started_at=(
                item_started_at
                if isinstance((item_started_at := result.get("started_at")), str)
                and len(item_started_at) <= 64
                else datetime.now(timezone.utc).isoformat()
            ),
            status=status, exit_code=exit_code if type(exit_code) is int else None,
            operator_email=operator_email)
        self.remote_processes[process_id] = record
        self._trim_remote_history()
        self._audit("isolated_process_started", request_id=request_id, process_id=process_id,
            project=project, pid=record.pid, status=record.status, operator_email=operator_email)
        await self.send({"type": "process_started", "request_id": request_id, **record.public()})
        if record.status in {"running", "stopping"}:
            record.poller = asyncio.create_task(self._poll_remote_process(record))
        else:
            await self.send({"type": "process_exit", "process_id": process_id,
                "exit_code": record.exit_code, "status": record.status})
        return record

    async def _approve_local(
        self,
        project: str,
        operation: str,
        command: str,
        request_id: str | None = None,
        operator_email: str | None = None,
    ) -> None:
        if not self.require_local_approval:
            return
        command_digest = hashlib.sha256(command.encode("utf-8")).hexdigest()
        try:
            approved = await self.approval_gate.approve(project=project, operation=operation, command=command, operator=operator_email)
        except Exception as exc:
            self._audit(
                "local_approval_unavailable",
                request_id=request_id,
                project=project,
                operation=operation,
                command_sha256=command_digest,
                reason=type(exc).__name__,
                operator_email=operator_email,
            )
            await self.send({
                "type": "audit_event",
                "event": "local_approval_unavailable",
                "request_id": request_id,
                "project": project,
                "operation": operation,
                "command_sha256": command_digest,
                "approved": False,
                "operator_email": operator_email,
            })
            raise
        self._audit(
            "local_approval_result",
            request_id=request_id,
            project=project,
            operation=operation,
            command_sha256=command_digest,
            approved=approved,
            approval_method="agent_host_tty",
            operator_email=operator_email,
        )
        await self.send({
            "type": "audit_event",
            "event": "local_approval_result",
            "request_id": request_id,
            "project": project,
            "operation": operation,
            "command_sha256": command_digest,
            "approved": approved,
            "operator_email": operator_email,
        })
        if not approved:
            raise ValueError("Persetujuan lokal ditolak. Operasi dibatalkan.")

    def _sandbox_argv(self, project_path: Path, argv: list[str]) -> list[str]:
        if not self.sandbox_required:
            return argv
        cache = cache_directory(project_path)
        return build_sandbox_command(argv, project_path, cache)

    def set_websocket(self, websocket) -> None:
        self.websocket = websocket

    async def send(self, payload: dict) -> None:
        ws = self.websocket
        if ws is None:
            return
        try:
            await ws.send(json.dumps(payload, ensure_ascii=False))
        except (ConnectionClosed, OSError, RuntimeError):
            return

    def _trim_history(self) -> None:
        if len(self.processes) <= MAX_PROCESS_HISTORY:
            return
        completed = [p for p in self.processes.values() if p.status != "running"]
        completed.sort(key=lambda p: p.started_at)
        for record in completed[: max(0, len(self.processes) - MAX_PROCESS_HISTORY)]:
            self.processes.pop(record.process_id, None)

    async def _launch(
        self,
        project: str,
        argv: list[str],
        command: str,
        kind: str,
        script: str,
        package_manager: str,
        raw_command: str | None = None,
        request_id: str | None = None,
        operator_email: str | None = None,
    ) -> ManagedProcess:
        self._assert_direct_execution_allowed()
        active = sum(1 for item in self.processes.values() if item.status in {"running", "stopping"})
        if active >= MAX_ACTIVE_PROCESSES:
            raise ValueError(f"Maksimal {MAX_ACTIVE_PROCESSES} proses dikelola berjalan bersamaan.")
        path = project_directory(self.root, project)
        process_id = secrets.token_hex(6)
        command_digest = hashlib.sha256((raw_command or command).encode("utf-8")).hexdigest()
        self._audit("execution_starting", request_id=request_id, process_id=process_id, project=project, kind=kind, command_sha256=command_digest, operator_email=operator_email)
        try:
            launch_argv = self._sandbox_argv(path, argv)
        except Exception as exc:
            self._audit(
                "execution_blocked",
                request_id=request_id,
                process_id=process_id,
                project=project,
                kind=kind,
                reason=type(exc).__name__,
                operator_email=operator_email,
            )
            raise
        process = await asyncio.create_subprocess_exec(
            *launch_argv,
            cwd=str(path),
            env={**os.environ.copy(), "GIT_TERMINAL_PROMPT": "0"},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            self._audit("execution_started", request_id=request_id, process_id=process_id, project=project, kind=kind, pid=process.pid, operator_email=operator_email)
        except Exception:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            raise
        record = ManagedProcess(
            process_id=process_id,
            project=project,
            script=script,
            package_manager=package_manager,
            command=command,
            kind=kind,
            argv=argv,
            raw_command=raw_command,
            cwd=str(path),
            process=process,
            started_at=datetime.now(timezone.utc).isoformat(),
            operator_email=operator_email,
        )
        self.processes[process_id] = record
        self._trim_history()
        await self.send({"type": "process_started", "request_id": request_id, **record.public()})
        record.watcher = asyncio.create_task(self._watch(record))
        return record

    async def start(
        self,
        project: str,
        script: str,
        request_id: str | None = None,
        require_local_approval: bool = True,
        operator_email: str | None = None,
    ) -> ManagedProcess | RemoteManagedProcess:
        path = project_directory(self.root, project)
        package = read_package(path)
        scripts = package.get("scripts", {})
        if not isinstance(scripts, dict) or script not in scripts or not isinstance(scripts[script], str):
            raise ValueError("Script tidak ditemukan pada package.json proyek ini.")
        manager = detect_package_manager(path, package)
        argv = build_script_command(manager, script)
        if self.execution_mode == "production":
            return await self._start_remote_script(project, script, argv, manager, request_id, operator_email)
        if require_local_approval:
            script_body = scripts[script]
            await self._approve_local(
                project,
                "package script",
                f"{manager} run {script}\npackage.json script body:\n{script_body}",
                request_id,
                operator_email,
            )
        return await self._launch(
            project, argv, f"{manager} run {script}", "script", script, manager,
            request_id=request_id,
            operator_email=operator_email,
        )

    async def start_terminal(
        self,
        project: str,
        command: str,
        approved: bool,
        request_id: str | None = None,
        require_local_approval: bool = True,
        operator_email: str | None = None,
    ) -> ManagedProcess | RemoteManagedProcess:
        path = project_directory(self.root, project)
        argv, display_command, mutating = parse_terminal_command(command)
        if mutating and not approved:
            raise ValueError("Perintah ini mengubah repository atau dependency. Konfirmasi persetujuan diperlukan.")
        executable = Path(argv[0]).name
        if self.execution_mode == "production" and executable == "git" and mutating:
            raise ValueError("Git mutation production harus melalui Git Manager agar target dan argv divalidasi oleh Broker.")
        is_package_script = executable in {"npm", "pnpm", "yarn", "bun"} and len(argv) == 3 and argv[1] == "run"
        if is_package_script:
            package = read_package(path)
            scripts = package.get("scripts", {})
            if not isinstance(scripts, dict) or argv[2] not in scripts or not isinstance(scripts[argv[2]], str):
                raise ValueError("Script tersebut tidak ditemukan pada package.json proyek.")
            if self.execution_mode == "production":
                return await self._start_remote_script(
                    project, argv[2], argv, executable, request_id, operator_email,
                )
            approval_command = display_command + f"\\npackage.json script body:\\n{scripts[argv[2]]}"
        else:
            approval_command = display_command

        if self.execution_mode == "production":
            return await self._run_remote_one_shot(
                project=project, operation="command_console", argv=argv,
                command=display_command, kind="terminal", script="terminal",
                package_manager="command-console", raw_command=command,
                request_id=request_id, operator_email=operator_email,
            )

        self._assert_direct_execution_allowed()
        if require_local_approval:
            await self._approve_local(project, "command console", approval_command, request_id, operator_email)
        return await self._launch(
            project, argv, display_command, "terminal", "terminal", "command-console",
            raw_command=command, request_id=request_id, operator_email=operator_email,
        )

    async def start_shell_script(
        self,
        project: str,
        script: str,
        approved: bool,
        request_id: str | None = None,
        require_local_approval: bool = True,
        operator_email: str | None = None,
    ) -> ManagedProcess | RemoteManagedProcess:
        """Run a pasted Bash script through the approved execution boundary."""
        clean_script = normalize_pasted_shell_script(script)
        if not approved:
            raise ValueError("Eksekusi Bash membutuhkan persetujuan eksplisit.")
        bash = shutil.which("bash")
        if not bash:
            raise ValueError("Bash tidak ditemukan di laptop.")
        line_count = len([line for line in clean_script.splitlines() if line.strip()])
        first_line = next((line.strip() for line in clean_script.splitlines() if line.strip()), "Bash script")
        label = first_line[:100] + (f" … (+{line_count - 1} baris)" if line_count > 1 else "")
        argv = [bash, "--noprofile", "--norc", "-c", clean_script]
        if self.execution_mode == "production":
            return await self._run_remote_one_shot(
                project=project, operation="bash_script", argv=argv,
                command=label, kind="shell", script="shell-script",
                package_manager="bash", raw_command=clean_script,
                request_id=request_id, operator_email=operator_email,
            )
        self._assert_direct_execution_allowed()
        if require_local_approval:
            await self._approve_local(project, "Bash script", clean_script, request_id, operator_email)
        return await self._launch(
            project, argv, label, "shell", "shell-script", "bash",
            raw_command=clean_script, request_id=request_id, operator_email=operator_email,
        )

    async def git_status(self, project: str, request_id: str | None = None) -> None:
        path = project_directory(self.root, project)
        if not is_git_repository(path):
            await self.send({"type": "git_status", "request_id": request_id, "project": project, "is_git": False, "message": "Folder ini belum memiliki repository Git lokal."})
            return
        if self.execution_mode == "production" and not (path / ".git").is_dir():
            raise ValueError("Repository Git produksi harus memiliki metadata .git directory di dalam proyek.")
        git = shutil.which("git")
        if not git:
            raise ValueError("Git belum terpasang di laptop.")
        if self.execution_mode == "production":
            self._audit("git_status_requested", request_id=request_id, project=project)
            result = await self._request_remote_execution(
                project=project,
                operation="command_console",
                argv=[git, "--no-optional-locks", "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-b"],
                request_id=request_id,
            )
            self._audit("git_status_finished", request_id=request_id, project=project, exit_code=result["exit_code"])
            if result["exit_code"] != 0:
                raise ValueError(str(result.get("output") or "Gagal membaca git status.")[-2000:])
            status = result.get("output", "")
            if not isinstance(status, str):
                raise RuntimeError("Executor returned invalid Git status output.")
            status = status[-16000:]
            remotes_raw = ""
            recent = ""
        else:
            self._assert_direct_execution_allowed()
            env = os.environ.copy()
            env["GIT_TERMINAL_PROMPT"] = "0"

            async def capture(*args: str) -> tuple[int, str]:
                launch_argv = self._sandbox_argv(path, [git, *args])
                proc = await asyncio.create_subprocess_exec(
                    *launch_argv, cwd=str(path), env=env,
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT, start_new_session=True,
                )
                raw, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
                return proc.returncode or 0, raw.decode("utf-8", errors="replace")[-16000:]

            code, top = await capture("rev-parse", "--show-toplevel")
            if code != 0 or Path(top.strip()).resolve() != path:
                raise ValueError("Repository Git harus berada tepat di root proyek terpilih.")
            code, status = await capture("status", "--porcelain=v1", "-b")
            if code != 0:
                raise ValueError(status.strip() or "Gagal membaca git status.")
            _, remotes_raw = await capture("remote", "-v")
            _, recent = await capture("log", "-5", "--oneline", "--decorate")

        lines = status.splitlines()
        header = lines[0] if lines else "## (unknown)"
        branch = header[3:].split("...", 1)[0].split(" [", 1)[0] if header.startswith("## ") else "(unknown)"
        upstream = header.split("...", 1)[1].split(" [", 1)[0] if "..." in header else None
        ahead = behind = 0
        match = re.search(r"\[([^]]+)\]", header)
        if match:
            ahead_match = re.search(r"ahead (\d+)", match.group(1))
            behind_match = re.search(r"behind (\d+)", match.group(1))
            ahead = int(ahead_match.group(1)) if ahead_match else 0
            behind = int(behind_match.group(1)) if behind_match else 0
        staged, modified, untracked = [], [], []
        for line in lines[1:]:
            if len(line) < 4:
                continue
            code_pair, filename = line[:2], line[3:]
            if code_pair == "??":
                untracked.append(filename)
            else:
                if code_pair[0] != " ":
                    staged.append(filename)
                if code_pair[1] != " ":
                    modified.append(filename)
        remotes = []
        seen = set()
        for line in remotes_raw.splitlines():
            bits = line.split()
            if len(bits) >= 3 and bits[0] not in seen:
                seen.add(bits[0])
                remotes.append({"name": bits[0], "url": _sanitize_remote(bits[1]), "kind": bits[2].strip("()")})
        await self.send({
            "type": "git_status", "request_id": request_id, "project": project,
            "is_git": True, "branch": branch[:120], "upstream": upstream[:180] if upstream else None,
            "ahead": ahead, "behind": behind,
            "staged": [name[:180] for name in staged[:20]],
            "modified": [name[:180] for name in modified[:20]],
            "untracked": [name[:180] for name in untracked[:20]],
            "remotes": [{**item, "url": item["url"][:300]} for item in remotes[:8]],
            "recent_commits": [line[:300] for line in recent.splitlines()[:5]],
        })

    async def git_action(
        self,
        project: str,
        action: str,
        approved: bool,
        message: str = "",
        branch: str = "",
        request_id: str | None = None,
        operator_email: str | None = None,
    ) -> None:
        if self.execution_mode != "production":
            self._assert_direct_execution_allowed()
        path = project_directory(self.root, project)
        if not is_git_repository(path):
            raise ValueError("Proyek ini belum memiliki repository Git lokal.")
        if self.execution_mode == "production" and not (path / ".git").is_dir():
            raise ValueError("Repository Git produksi harus memiliki metadata .git directory di dalam proyek.")
        git = shutil.which("git")
        if not git:
            raise ValueError("Git belum terpasang di laptop.")
        if branch and (not isinstance(branch, str) or branch.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", branch) or ".." in branch.split("/")):
            raise ValueError("Nama branch tidak valid.")
        if self.execution_mode == "production" and action in {"pull", "push"} and not branch:
            raise ValueError("Operasi Git pull/push wajib menyebutkan branch tujuan secara eksplisit.")
        actions: dict[str, list[str]] = {
            "fetch": ["fetch", "--prune", "origin"],
            "pull": ["pull", "--ff-only", "origin", branch] if branch else ["pull", "--ff-only"],
            "push": ["push", "origin", branch] if branch else ["push"],
            "stage_all": ["add", "--all"],
            "branch_list": ["branch", "-a", "-vv"],
            "remote_list": ["remote", "-v"],
            "log": ["log", "-12", "--oneline", "--decorate"],
            "diff": ["diff", "--stat"],
        }
        if action == "commit":
            if not isinstance(message, str):
                raise ValueError("Pesan commit tidak valid.")
            clean_message = message.strip()
            if not clean_message or len(clean_message) > 160 or "\n" in clean_message or "\r" in clean_message:
                raise ValueError("Pesan commit wajib 1–160 karakter.")
            args = ["commit", "-m", clean_message]
        elif action == "checkout":
            if not isinstance(branch, str) or branch.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", branch) or ".." in branch.split("/"):
                raise ValueError("Nama branch tidak valid.")
            args = ["switch", branch]
        else:
            args = actions.get(action, [])
        if not args:
            raise ValueError("Operasi Git tidak dikenal.")
        mutating = action in {"fetch", "pull", "push", "stage_all", "commit", "checkout"}
        if mutating and not approved:
            raise ValueError("Operasi Git ini membutuhkan konfirmasi pengguna.")
        if self.execution_mode == "production":
            self._audit("git_action_requested", request_id=request_id, project=project, action=action, operator_email=operator_email)
            operation = {
                "fetch": "git_fetch",
                "pull": "git_pull",
                "push": "git_push",
                "stage_all": "git_stage",
                "commit": "git_commit",
                "checkout": "git_checkout",
            }.get(action, "command_console")
            result = await self._request_remote_execution(
                project=project, operation=operation, argv=[git, *args],
                request_id=request_id, operator_email=operator_email,
            )
            success = result.get("ok") is True and result.get("timed_out") is not True
            output = result.get("output", "")
            if not isinstance(output, str):
                output = ""
            if action == "remote_list":
                output = re.sub(r"(https?://)[^/@]+@", r"\1***@", output)
            self._audit(
                "git_action_finished", request_id=request_id, project=project,
                action=action, success=success, exit_code=result["exit_code"],
                outcome="timeout" if result.get("timed_out") is True else None,
                operator_email=operator_email,
            )
            await self.send({
                "type": "git_result", "request_id": request_id, "project": project,
                "action": action, "success": success, "exit_code": result["exit_code"],
                "output": output or ("Git operation completed." if success else "Git operation failed."),
            })
            return
        if mutating:
            await self._approve_local(project, f"Git {action}", "git " + " ".join(args), request_id, operator_email)
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        try:
            launch_argv = self._sandbox_argv(path, [git, *args])
            proc = await asyncio.create_subprocess_exec(*launch_argv, cwd=str(path), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout=90)
            output = raw.decode("utf-8", errors="replace")[-10000:]
            if action == "remote_list":
                output = re.sub(r"(https?://)[^/@]+@", r"\1***@", output)
            self._audit("git_action_finished", request_id=request_id, project=project, action=action, success=proc.returncode == 0, exit_code=proc.returncode, operator_email=operator_email)
            await self.send({"type": "git_result", "request_id": request_id, "project": project, "action": action, "success": proc.returncode == 0, "exit_code": proc.returncode, "output": output or ("Git operation completed." if proc.returncode == 0 else "Git operation failed.")})
            await self.git_status(project)
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
            self._audit("git_action_finished", request_id=request_id, project=project, action=action, success=False, outcome="timeout", operator_email=operator_email)
            raise ValueError("Operasi Git melewati batas waktu 90 detik.")

    async def _watch(self, record: ManagedProcess) -> None:
        assert record.process.stdout is not None
        try:
            while True:
                raw = await record.process.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if len(line) > MAX_LOG_LINE:
                    line = line[:MAX_LOG_LINE] + " … [line truncated]"
                record.output.append(line)
                await self.send({
                    "type": "process_log",
                    "process_id": record.process_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "line": line,
                })
            exit_code = await record.process.wait()
            record.exit_code = exit_code
            if record.stop_requested:
                record.status = "stopped"
            else:
                record.status = "completed" if exit_code == 0 else "failed"
            self._audit("execution_finished", process_id=record.process_id, project=record.project, kind=record.kind, status=record.status, exit_code=exit_code, operator_email=record.operator_email)
            await self.send({
                "type": "process_exit",
                "process_id": record.process_id,
                "exit_code": exit_code,
                "status": record.status,
            })
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # Keep the agent alive if a process stream fails.
            record.status = "failed"
            await self.send({"type": "process_exit", "process_id": record.process_id, "exit_code": record.exit_code, "status": "failed", "message": str(exc)[:300]})

    async def stop(
        self,
        process_id: str,
        request_id: str | None = None,
        require_local_approval: bool = True,
        operator_email: str | None = None,
    ) -> None:
        if self.execution_mode == "production":
            record = self.remote_processes.get(process_id)
            if record is None:
                raise ValueError("Proses terisolasi tidak ditemukan atau belum dimuat.")
            if record.status not in {"running", "stopping"}:
                raise ValueError("Proses tersebut sudah selesai.")
            self._audit("isolated_process_stop_requested", request_id=request_id,
                process_id=process_id, project=record.project, operator_email=operator_email)
            result = await self._request_remote_process(action="stop", project=record.project,
                request_id=request_id, process_id=process_id, operator_email=operator_email)
            status = result.get("status", "stopped")
            if not isinstance(status, str) or status not in {"running", "stopping", "completed", "failed", "stopped"}:
                raise RuntimeError("Isolated Executor returned an invalid stop status.")
            record.status = status
            exit_code = result.get("exit_code")
            record.exit_code = exit_code if type(exit_code) is int else None
            self._audit("isolated_process_stopped", request_id=request_id, process_id=process_id,
                project=record.project, status=record.status, operator_email=operator_email)
            await self.send({"type": "process_stopped", "request_id": request_id, "process_id": process_id})
            if record.poller is None or record.poller.done():
                record.poller = asyncio.create_task(self._poll_remote_process(record))
            return
        record = self.processes.get(process_id)
        if not record:
            raise ValueError("Proses tidak ditemukan atau sudah tidak tercatat.")
        if record.status != "running" or record.process.returncode is not None:
            raise ValueError("Proses tersebut sudah selesai.")
        if require_local_approval:
            await self._approve_local(record.project, "stop process", f"Stop {record.kind}: {record.command}", request_id, operator_email)
        record.stop_requested = True
        record.status = "stopping"
        try:
            os.killpg(record.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(record.process.wait(), timeout=5)
        except asyncio.TimeoutError:
            try:
                os.killpg(record.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await record.process.wait()
        await self.send({"type": "process_stopped", "request_id": request_id, "process_id": process_id})

    async def restart(
        self,
        process_id: str,
        request_id: str | None = None,
        approved: bool = False,
        operator_email: str | None = None,
    ) -> ManagedProcess | RemoteManagedProcess:
        if self.execution_mode == "production":
            record = self.remote_processes.get(process_id)
            if record is None:
                raise ValueError("Proses terisolasi tidak ditemukan atau belum dimuat.")
            base_request_id = (request_id or secrets.token_urlsafe(18))[:80]
            start_request_id = f"{base_request_id}:start"
            if record.kind == "shell" and record.raw_command:
                return await self.start_shell_script(
                    record.project, record.raw_command, approved=True,
                    request_id=start_request_id, require_local_approval=False,
                    operator_email=operator_email,
                )
            if record.kind == "terminal" and record.raw_command:
                return await self.start_terminal(
                    record.project, record.raw_command, approved=True,
                    request_id=start_request_id, require_local_approval=False,
                    operator_email=operator_email,
                )
            if not record.script:
                raise ValueError("Restart tidak memiliki metadata package script yang valid.")
            if record.status in {"running", "stopping"}:
                await self.stop(process_id, f"{base_request_id}:stop", operator_email=operator_email)
            # Stop and start are two independent Broker approvals with distinct replay IDs.
            return await self.start(
                record.project, record.script, request_id=start_request_id,
                require_local_approval=False, operator_email=operator_email,
            )
        record = self.processes.get(process_id)
        if not record:
            raise ValueError("Proses tidak ditemukan atau sudah tidak tercatat.")
        project, script, kind, raw_command = record.project, record.script, record.kind, record.raw_command
        if kind in {"shell", "terminal"} and not approved:
            raise ValueError("Restart membutuhkan konfirmasi dashboard.")
        restart_command = raw_command or f"{record.package_manager} run {script}"
        await self._approve_local(
            project,
            "restart process",
            f"Restart {kind}: {record.command}\nCommand to rerun:\n{restart_command}",
            request_id,
            operator_email,
        )
        if record.status in {"running", "stopping"} or record.process.returncode is None:
            await self.stop(process_id, require_local_approval=False, operator_email=operator_email)
        if kind == "shell" and raw_command:
            return await self.start_shell_script(project, raw_command, approved=approved, request_id=request_id, require_local_approval=False, operator_email=operator_email)
        if kind == "terminal" and raw_command:
            return await self.start_terminal(project, raw_command, approved=approved, request_id=request_id, require_local_approval=False, operator_email=operator_email)
        return await self.start(project, script, request_id, require_local_approval=False, operator_email=operator_email)

    async def handle(self, raw: str) -> None:
        request_id = None
        try:
            message = json.loads(raw)
            if isinstance(message, dict) and message.get("type") == "connected":
                return
            if not isinstance(message, dict) or message.get("type") not in ALLOWED_MESSAGES:
                raise ValueError("Operasi tidak didukung.")
            request_id = message.get("request_id")
            kind = message["type"]
            candidate_email = message.get("operator_email")
            operator_email = (
                candidate_email.strip().lower()
                if message.get("operator_authentication") == "cloudflare_access"
                and isinstance(candidate_email, str)
                and len(candidate_email) <= 320
                and re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,255}", candidate_email.strip())
                else None
            )
            if kind in {"run_script", "run_terminal_command", "run_shell_script", "git_action", "stop_process", "restart_process"}:
                self._audit(
                    "command_requested", request_id=request_id, operation=kind,
                    project=message.get("project") if isinstance(message.get("project"), str) else None,
                    client_approval_flag=bool(message.get("approved")),
                    operator_email=operator_email,
                )
                if message.get("approved") is True:
                    self._audit("client_approval_flag_received", request_id=request_id, operation=kind, operator_email=operator_email)
            if kind == "list_folders":
                folders = list_folders(self.root)
                if self.execution_mode == "production":
                    folders = [item for item in folders if item["name"] in self.broker_projects]
                await self.send({"type": "folder_list", "request_id": request_id, "folders": folders})
            elif kind == "create_folder":
                if self.execution_mode == "production":
                    raise PermissionError("Production Agent project roots are read-only; create and grant projects through the owner workflow.")
                target = create_folder(self.root, message.get("name"))
                await self.send({"type": "folder_created", "request_id": request_id, "name": target.name, "path": f"~/Downloads/{target.name}"})
            elif kind == "list_projects":
                projects = list_projects(self.root)
                if self.execution_mode == "production":
                    projects = [item for item in projects if item["name"] in self.broker_projects]
                await self.send({"type": "projects_list", "request_id": request_id, "projects": projects})
            elif kind == "list_processes":
                if self.execution_mode == "production":
                    if not self.broker_projects:
                        raise PermissionError(
                            "Production process listing requires an explicit Broker project allowlist."
                        )
                    projects = sorted(self.broker_projects)
                    collected: dict[str, RemoteManagedProcess] = {}
                    for project_name in projects:
                        result = await self._request_remote_process(
                            action="list", project=project_name, request_id=request_id
                        )
                        for item in result.get("processes", []):
                            if not isinstance(item, dict) or not isinstance(item.get("process_id"), str):
                                continue
                            process_id = item["process_id"]
                            record = self.remote_processes.get(process_id)
                            if record is None:
                                record = RemoteManagedProcess(
                                    process_id=process_id, project=project_name,
                                    script=item.get("script") if isinstance(item.get("script"), str) and SCRIPT_PATTERN.fullmatch(item.get("script")) else "",
                                    package_manager=item.get("package_manager") if isinstance(item.get("package_manager"), str) and item.get("package_manager") in {"npm", "pnpm", "yarn", "bun"} else "unknown",
                                    command=(
                                        f"{item.get('package_manager')} run {item.get('script')}"
                                        if isinstance(item.get("package_manager"), str)
                                        and item.get("package_manager") in {"npm", "pnpm", "yarn", "bun"}
                                        and isinstance(item.get("script"), str)
                                        and SCRIPT_PATTERN.fullmatch(item.get("script"))
                                        else "Executor-managed process"
                                    ),
                                    kind="script", argv=[], cwd=str(self.root / project_name),
                                    pid=item.get("pid") if type(item.get("pid")) is int else None,
                                    started_at=(
                                        item.get("started_at")
                                        if isinstance(item.get("started_at"), str) and len(item.get("started_at")) <= 64
                                        else datetime.now(timezone.utc).isoformat()
                                    ),
                                    status=item.get("status", "unknown"), exit_code=item.get("exit_code"),
                                )
                                self.remote_processes[process_id] = record
                            else:
                                status = item.get("status", record.status)
                                record.status = status if isinstance(status, str) and status in {"running", "stopping", "completed", "failed", "stopped"} else "unknown"
                                exit_code = item.get("exit_code")
                                record.exit_code = exit_code if type(exit_code) is int else None
                            collected[process_id] = record
                    for record in self.remote_processes.values():
                        if record.kind in {"terminal", "shell"} and record.status not in {"running", "stopping"}:
                            collected.setdefault(record.process_id, record)
                    self._trim_remote_history()
                    records = sorted(collected.values(), key=lambda p: p.started_at, reverse=True)[:MAX_PROCESS_HISTORY]
                    await self.send({
                        "type": "processes_list", "request_id": request_id,
                        "processes": [p.public() for p in records],
                    })
                    # Replay bounded Executor output before starting pollers to avoid duplicates.
                    for record in records[:MAX_PROCESS_LOG_REPLAY]:
                        try:
                            replay = await self._request_remote_process(
                                action="read", project=record.project,
                                process_id=record.process_id, after_sequence=0,
                                request_id=request_id,
                            )
                        except (OSError, RuntimeError, ValueError, TypeError):
                            continue
                        if replay.get("truncated") is True:
                            await self.send({
                                "type": "process_log", "process_id": record.process_id,
                                "line": "… [earlier output omitted; showing the retained tail]",
                                "replay": True,
                            })
                        for item in replay.get("lines", []):
                            if not isinstance(item, dict):
                                continue
                            sequence, line = item.get("sequence"), item.get("line")
                            if type(sequence) is int and sequence > record.sequence and isinstance(line, str):
                                record.sequence = sequence
                                clean_line = line[:MAX_LOG_LINE]
                                record.output.append(clean_line)
                                await self.send({
                                    "type": "process_log", "process_id": record.process_id,
                                    "line": clean_line, "replay": True,
                                })
                    for record in records:
                        if record.status in {"running", "stopping"} and (record.poller is None or record.poller.done()):
                            record.poller = asyncio.create_task(self._poll_remote_process(record))
                    return
                records = sorted(self.processes.values(), key=lambda p: p.started_at, reverse=True)[:MAX_PROCESS_HISTORY]
                items = [p.public() for p in records]
                await self.send({"type": "processes_list", "request_id": request_id, "processes": items})
                # Replay a short tail so a dashboard opened after process start can still inspect logs.
                replayable = records[:MAX_PROCESS_LOG_REPLAY]
                for record in replayable:
                    for line in list(record.output)[-20:]:
                        await self.send({"type": "process_log", "process_id": record.process_id, "line": line, "replay": True})
            elif kind == "run_script":
                await self.start(message.get("project"), message.get("script"), request_id, operator_email=operator_email)
            elif kind == "stop_process":
                await self.stop(message.get("process_id"), request_id, operator_email=operator_email)
            elif kind == "restart_process":
                await self.restart(message.get("process_id"), request_id, bool(message.get("approved")), operator_email)
            elif kind == "git_status":
                await self.git_status(message.get("project"), request_id)
            elif kind == "git_action":
                await self.git_action(
                    message.get("project"), message.get("action"),
                    bool(message.get("approved")), message.get("message", ""),
                    message.get("branch", ""), request_id, operator_email,
                )
            elif kind == "run_terminal_command":
                await self.start_terminal(
                    message.get("project"), message.get("command", ""),
                    bool(message.get("approved")), request_id, operator_email=operator_email,
                )
            elif kind == "run_shell_script":
                await self.start_shell_script(
                    message.get("project"), message.get("script", ""),
                    bool(message.get("approved")), request_id, operator_email=operator_email,
                )
        except FileExistsError:
            await self.send({"type": "error", "request_id": request_id, "message": "Folder dengan nama tersebut sudah ada."})
        except (ValueError, TypeError, RuntimeError, json.JSONDecodeError) as exc:
            await self.send({"type": "error", "request_id": request_id, "message": str(exc)})
        except asyncio.TimeoutError:
            await self.send({"type": "error", "request_id": request_id, "message": "Operasi melewati batas waktu."})
        except OSError as exc:
            await self.send({"type": "error", "request_id": request_id, "message": f"Operasi gagal: {exc.strerror or 'system error'}"})

    async def shutdown(self) -> None:
        running = [p for p in self.processes.values() if p.status in {"running", "stopping"} and p.process.returncode is None]
        for record in running:
            record.stop_requested = True
            try:
                os.killpg(record.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for record in running:
            try:
                await asyncio.wait_for(record.process.wait(), timeout=3)
            except asyncio.TimeoutError:
                try:
                    os.killpg(record.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await record.process.wait()
        tasks = [p.watcher for p in running if p.watcher and not p.watcher.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        remote_pollers = [p.poller for p in self.remote_processes.values() if p.poller and not p.poller.done()]
        for task in remote_pollers:
            task.cancel()
        if remote_pollers:
            await asyncio.gather(*remote_pollers, return_exceptions=True)


async def run() -> None:
    if connect is None:
        raise RuntimeError("Dependency 'websockets' belum terpasang. Jalankan agent/run.sh untuk menyiapkannya.")
    base_url = os.environ["NEXBRIDGE_WS_URL"].rstrip("/")
    execution_mode = os.environ.get("NEXBRIDGE_EXECUTION_MODE", "production").strip().lower()
    device_id = os.environ.get("NEXBRIDGE_DEVICE_ID", "ubuntu-main")
    token = os.environ["NEXBRIDGE_AGENT_TOKEN"]
    access_client_id = os.environ.get("NEXBRIDGE_ACCESS_CLIENT_ID", "").strip()
    access_client_secret = os.environ.get("NEXBRIDGE_ACCESS_CLIENT_SECRET", "").strip()
    access_required = os.environ.get("NEXBRIDGE_ACCESS_REQUIRED", "false").strip().lower() == "true"
    access_headers = build_relay_headers(token, access_client_id, access_client_secret, access_required)
    broker_socket_name = os.environ.get("NEXBRIDGE_BROKER_SOCKET", "").strip() or None
    broker_uid = None
    broker_projects: set[str] = set()
    if execution_mode == "production":
        agent_uid = parse_uid("NEXBRIDGE_AGENT_UID", os.environ.get("NEXBRIDGE_AGENT_UID", ""))
        broker_uid = parse_uid("NEXBRIDGE_BROKER_UID", os.environ.get("NEXBRIDGE_BROKER_UID", ""))
        executor_uid = parse_uid("NEXBRIDGE_EXECUTOR_UID", os.environ.get("NEXBRIDGE_EXECUTOR_UID", ""))
        approval_gid = parse_uid("NEXBRIDGE_APPROVAL_GID", os.environ.get("NEXBRIDGE_APPROVAL_GID", ""))
        require_distinct_service_uids(agent_uid=agent_uid, broker_uid=broker_uid, executor_uid=executor_uid)
        validate_service_identity("agent", expected_uid=agent_uid)
        validate_named_group_id("nexbridge-approval", approval_gid)
        validate_account_groups(
            agent_uid,
            forbidden_groups={"nexbridge-approval", "nexbridge-project-read", "nexbridge-project-write"},
        )
        if not broker_socket_name or not broker_socket_name.startswith("@nexbridge-"):
            raise RuntimeError("Production Agent requires an abstract NEXBRIDGE_BROKER_SOCKET.")
        broker_projects = set(parse_project_names(os.environ.get("NEXBRIDGE_BROKER_PROJECTS", "")))
        root = validate_agent_project_root(Path(os.environ.get("NEXBRIDGE_PROJECT_ROOT", "")), broker_projects)
        validate_agent_metadata_mount(root, Path("/var/lib/nexbridge-project-metadata"))
    else:
        root = allowed_directory("development")
        # Staging is a connectivity-first local execution path. Keep the
        # Landlock preflight for loopback development, but do not let a
        # kernel-specific sandbox probe prevent the remote Staging Agent
        # from connecting and executing approved local operations.
        if execution_mode == "development":
            await verify_sandbox(root)
    validate_execution_target(
        base_url,
        execution_mode,
        broker_socket_name=broker_socket_name,
        broker_uid=broker_uid,
        broker_projects=broker_projects,
        agent_uid=agent_uid if execution_mode == "production" else None,
        executor_uid=executor_uid if execution_mode == "production" else None,
        approval_gid=approval_gid if execution_mode == "production" else None,
        staging_relay_host=(os.environ.get("NEXBRIDGE_STAGING_RELAY_HOST", "").strip() or None)
        if execution_mode == "staging" else None,
    )
    url = f"{base_url}/ws/{quote(device_id, safe='')}?role=agent"
    manager = ProcessManager(
        root, audit_log=AuditLog.default(), require_local_approval=True,
        # Staging intentionally uses direct local subprocesses so the
        # dashboard can exercise the Agent without Production services.
        # Development retains Landlock; Production is routed through Broker.
        sandbox_required=(execution_mode == "development"), execution_mode=execution_mode,
        broker_socket_name=broker_socket_name, broker_uid=broker_uid,
        broker_projects=broker_projects,
    )
    print(f"NexBridge Agent starting. Project root: {root}")
    print(f"Cloudflare Access service authentication: {'enabled' if access_client_id else 'local-token mode'}")
    print("Project access is restricted to immediate child folders containing package.json.")
    try:
        while True:
            try:
                async with connect(
                    url,
                    additional_headers=access_headers,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=64 * 1024,
                ) as ws:
                    manager.set_websocket(ws)
                    print("Connected to NexBridge relay. Waiting for project and process actions…")
                    async for raw in ws:
                        await manager.handle(raw)
            except InvalidStatus as exc:
                manager.set_websocket(None)
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", "unknown")
                print(f"Relay rejected Agent connection (HTTP {status}). Check AGENT_TOKEN, Cloudflare Access Service Token, and device ID. Retrying in 5 seconds…")
                await asyncio.sleep(5)
            except (OSError, ConnectionClosed) as exc:
                manager.set_websocket(None)
                print(f"Connection lost ({exc}). Reconnecting in 3 seconds…")
                await asyncio.sleep(3)
    finally:
        await manager.shutdown()


if __name__ == "__main__":
    def _handle_sigterm(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\nNexBridge Agent stopped. Managed project processes have been stopped.")
