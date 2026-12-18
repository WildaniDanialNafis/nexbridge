from __future__ import annotations

import os
import re
import secrets
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_MAX_ACTIVE = 8
_MAX_HISTORY = 40
_MAX_LINES = 100
_MAX_LINE_CHARS = 3000
_MAX_RUNTIME_SECONDS = 24 * 60 * 60
_WORKSPACE_ID = re.compile(r"^ws_[a-f0-9]{32}$")
_SNAPSHOT_SHA256 = re.compile(r"^[a-f0-9]{64}$")


@dataclass
class _ProcessRecord:
    process_id: str
    project: str
    script: str
    package_manager: str
    process: subprocess.Popen[bytes]
    workspace_id: str
    workspace_path: str
    snapshot_sha256: str
    cleanup_workspace: Callable[[str], None] | None
    cleanup_error: str | None
    started_at: float
    deadline: float
    output: deque[tuple[int, str]] = field(default_factory=lambda: deque(maxlen=_MAX_LINES))
    next_sequence: int = 1
    status: str = "running"
    exit_code: int | None = None
    stop_requested: bool = False
    reader: threading.Thread | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class ExecutorProcessTable:
    """Executor-local process supervisor. Call only after broker authorization.

    Process IDs are opaque, bound to their project, and never accepted from an
    Agent-facing socket without the broker's UID check. Output is a bounded
    sequence-numbered ring buffer; clients cannot request arbitrary file paths.
    """

    def __init__(
        self,
        *,
        max_active: int = _MAX_ACTIVE,
        max_runtime_seconds: int = _MAX_RUNTIME_SECONDS,
        cleanup_workspace: Callable[[str], None] | None = None,
    ):
        if type(max_active) is not int or not 1 <= max_active <= _MAX_ACTIVE:
            raise ValueError("Batas proses aktif tidak valid.")
        if type(max_runtime_seconds) is not int or not 1 <= max_runtime_seconds <= _MAX_RUNTIME_SECONDS:
            raise ValueError("Batas runtime proses tidak valid.")
        self.max_active = max_active
        self.max_runtime_seconds = max_runtime_seconds
        self.cleanup_workspace = cleanup_workspace
        self._records: dict[str, _ProcessRecord] = {}
        self._lock = threading.RLock()

    def start(
        self,
        *,
        project: Path,
        workspace_id: str,
        workspace: Path,
        snapshot_sha256: str,
        argv: list[str],
        environment: dict[str, str],
        script: str = "",
        package_manager: str = "",
    ) -> dict[str, Any]:
        if not isinstance(argv, list) or any(
            not isinstance(part, str) or not part or "\x00" in part for part in argv
        ):
            raise ValueError("Argumen proses tidak valid.")
        if not isinstance(environment, dict) or any(
            not isinstance(key, str) or not isinstance(value, str) or "\x00" in key or "\x00" in value
            for key, value in environment.items()
        ):
            raise ValueError("Lingkungan proses sandbox tidak valid.")
        project = Path(project).resolve(strict=True)
        workspace = Path(workspace).resolve(strict=True)
        if (
            not project.is_dir()
            or not workspace.is_dir()
            or not isinstance(workspace_id, str)
            or not _WORKSPACE_ID.fullmatch(workspace_id)
            or workspace.name != workspace_id
            or not isinstance(snapshot_sha256, str)
            or not _SNAPSHOT_SHA256.fullmatch(snapshot_sha256)
            or len(argv) < 9
            or not Path(argv[0]).is_absolute()
            or argv[1:3] != ["-m", "nexbridge_agent.sandbox_launcher"]
            or argv[3] != "--snapshot"
            or not Path(argv[4]).is_absolute()
            or Path(argv[4]).name != snapshot_sha256
            or Path(argv[4]).is_symlink()
            or not Path(argv[4]).is_dir()
            or argv[5] != "--workspace"
            or Path(argv[6]).resolve(strict=True) != workspace
            or argv[7] != "--"
        ):
            raise ValueError("Executor process must start through the isolated Landlock launcher.")
        if any(not isinstance(part, str) or not part or "\x00" in part for part in argv):
            raise ValueError("Argumen proses tidak valid.")
        with self._lock:
            active = sum(record.status in {"running", "stopping"} for record in self._records.values())
            if active >= self.max_active:
                raise RuntimeError("Batas proses aktif executor tercapai.")
            process = subprocess.Popen(
                argv,
                cwd=workspace,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
                bufsize=0,
            )
            process_id = secrets.token_urlsafe(18)
            now = time.monotonic()
            record = _ProcessRecord(
                process_id=process_id,
                project=str(project),
                script=script,
                package_manager=package_manager,
                process=process,
                workspace_id=workspace_id,
                workspace_path=str(workspace),
                snapshot_sha256=snapshot_sha256,
                cleanup_workspace=self.cleanup_workspace,
                cleanup_error=None,
                started_at=now,
                deadline=now + self.max_runtime_seconds,
            )
            self._records[process_id] = record
            self._trim_history_locked()
            record.reader = threading.Thread(target=self._drain, args=(record,), daemon=True, name=f"nexbridge-output-{process_id[:8]}")
            watcher = threading.Thread(target=self._watch, args=(record,), daemon=True, name=f"nexbridge-watch-{process_id[:8]}")
            try:
                record.reader.start()
                watcher.start()
            except Exception:
                self._terminate_group(record, signal.SIGKILL)
                process.wait()
                if record.reader.is_alive():
                    record.reader.join(timeout=5)
                if process.stdout is not None:
                    process.stdout.close()
                self._records.pop(process_id, None)
                if self.cleanup_workspace is not None:
                    self.cleanup_workspace(workspace_id)
                raise
            return self._public(record)

    def _append(self, record: _ProcessRecord, line: str) -> None:
        line = line[:_MAX_LINE_CHARS]
        with record.lock:
            sequence = record.next_sequence
            record.next_sequence += 1
            record.output.append((sequence, line))

    def _drain(self, record: _ProcessRecord) -> None:
        stream = record.process.stdout
        if stream is None:
            return
        pending = bytearray()
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                pending.extend(chunk)
                while b"\n" in pending:
                    raw, _, remainder = pending.partition(b"\n")
                    pending = bytearray(remainder)
                    self._append(record, raw.decode("utf-8", errors="replace").rstrip("\r"))
                # Bound a single unterminated line, even if the child floods output.
                if len(pending) > 16 * 1024:
                    self._append(record, pending[:_MAX_LINE_CHARS].decode("utf-8", errors="replace") + " … [line truncated]")
                    pending.clear()
            if pending:
                self._append(record, pending.decode("utf-8", errors="replace").rstrip("\r"))
        finally:
            stream.close()

    def _watch(self, record: _ProcessRecord) -> None:
        remaining = max(0.0, record.deadline - time.monotonic())
        try:
            exit_code = record.process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            self._terminate_group(record, signal.SIGKILL)
            exit_code = record.process.wait()
        if record.reader is not None:
            record.reader.join(timeout=5)
        with record.lock:
            record.exit_code = exit_code
            record.status = "stopped" if record.stop_requested else ("completed" if exit_code == 0 else "failed")
        if record.cleanup_workspace is not None:
            try:
                record.cleanup_workspace(record.workspace_id)
            except Exception as exc:
                with record.lock:
                    record.status = "failed"
                    record.cleanup_error = type(exc).__name__

    @staticmethod
    def _terminate_group(record: _ProcessRecord, sig: int) -> None:
        try:
            os.killpg(record.process.pid, sig)
        except ProcessLookupError:
            pass

    def read(self, *, process_id: str, project: Path, after_sequence: int = 0) -> dict[str, Any]:
        record = self._get(process_id, project)
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("Cursor output tidak valid.")
        with record.lock:
            lines = [{"sequence": seq, "line": line} for seq, line in record.output if seq > after_sequence]
            return {
                "process_id": record.process_id,
                "status": record.status,
                "exit_code": record.exit_code,
                "lines": lines,
                "next_sequence": record.next_sequence - 1,
                "truncated": bool(record.output and after_sequence < record.output[0][0] - 1),
            }

    def stop(self, *, process_id: str, project: Path, grace_seconds: float = 3.0) -> dict[str, Any]:
        record = self._get(process_id, project)
        if not isinstance(grace_seconds, (int, float)) or not 0 <= grace_seconds <= 10:
            raise ValueError("Grace period stop tidak valid.")
        with record.lock:
            if record.status not in {"running", "stopping"} or record.process.poll() is not None:
                return self._public(record)
            record.stop_requested = True
            record.status = "stopping"
        self._terminate_group(record, signal.SIGTERM)
        try:
            record.process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            self._terminate_group(record, signal.SIGKILL)
            record.process.wait()
        with record.lock:
            record.exit_code = record.process.returncode
            record.status = "stopped"
            return self._public(record)

    def list(self, *, project: Path | None = None) -> list[dict[str, Any]]:
        with self._lock:
            records = list(self._records.values())
        if project is not None:
            project_path = str(Path(project).resolve(strict=True))
            records = [item for item in records if item.project == project_path]
        records.sort(key=lambda item: item.started_at, reverse=True)
        return [self._public(item) for item in records[:_MAX_HISTORY]]

    def _get(self, process_id: str, project: Path) -> _ProcessRecord:
        if not isinstance(process_id, str) or not process_id or len(process_id) > 128:
            raise ValueError("ID proses tidak valid.")
        project_path = str(Path(project).resolve(strict=True))
        with self._lock:
            record = self._records.get(process_id)
        if record is None or record.project != project_path:
            raise PermissionError("Proses tidak ditemukan untuk proyek ini.")
        return record

    def _trim_history_locked(self) -> None:
        if len(self._records) <= _MAX_HISTORY:
            return
        completed = sorted(
            (item for item in self._records.values() if item.status not in {"running", "stopping"}),
            key=lambda item: item.started_at,
        )
        for item in completed[: max(0, len(self._records) - _MAX_HISTORY)]:
            self._records.pop(item.process_id, None)

    @staticmethod
    def _public(record: _ProcessRecord) -> dict[str, Any]:
        return {
            "process_id": record.process_id,
            "project": Path(record.project).name,
            "script": record.script,
            "package_manager": record.package_manager,
            "pid": record.process.pid,
            "started_at_monotonic": record.started_at,
            "status": record.status,
            "exit_code": record.exit_code,
            "workspace_id": record.workspace_id,
            "snapshot_sha256": record.snapshot_sha256,
            "cleanup_error": record.cleanup_error,
        }

    def shutdown(self) -> None:
        with self._lock:
            active = [item for item in self._records.values() if item.status in {"running", "stopping"}]
        for record in active:
            self._terminate_group(record, signal.SIGTERM)
        for record in active:
            try:
                record.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._terminate_group(record, signal.SIGKILL)
                record.process.wait()
            if record.reader is not None:
                record.reader.join(timeout=5)
            if record.cleanup_workspace is not None:
                record.cleanup_workspace(record.workspace_id)
