from __future__ import annotations

import os
import secrets
import signal
import sqlite3
import stat
import subprocess
import threading
import time
from datetime import datetime, timezone
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .service_runtime import reject_extended_acl

_MAX_ACTIVE = 8
_MAX_HISTORY = 40
_MAX_LINES = 100
_MAX_LINE_CHARS = 3000
_MAX_RUNTIME_SECONDS = 24 * 60 * 60


@dataclass
class _ProcessRecord:
    process_id: str
    project: str
    script: str
    package_manager: str
    process: subprocess.Popen[bytes]
    started_at: float
    deadline: float
    output: deque[tuple[int, str]] = field(default_factory=lambda: deque(maxlen=_MAX_LINES))
    next_sequence: int = 1
    status: str = "running"
    exit_code: int | None = None
    stop_requested: bool = False
    reader: threading.Thread | None = None
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    lock: threading.Lock = field(default_factory=threading.Lock)
    watcher: threading.Thread | None = None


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
        command_builder: Callable[[list[str], Path, dict[str, str]], list[str]] | None = None,
        history_path: Path | None = None,
    ):
        if type(max_active) is not int or not 1 <= max_active <= _MAX_ACTIVE:
            raise ValueError("Batas proses aktif tidak valid.")
        if type(max_runtime_seconds) is not int or not 1 <= max_runtime_seconds <= _MAX_RUNTIME_SECONDS:
            raise ValueError("Batas runtime proses tidak valid.")
        self.max_active = max_active
        self.max_runtime_seconds = max_runtime_seconds
        self.command_builder = command_builder
        self._records: dict[str, _ProcessRecord] = {}
        self._lock = threading.RLock()
        self._db_lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        if history_path is not None:
            self._open_history(Path(history_path))

    def _open_history(self, path: Path) -> None:
        if not path.is_absolute() or path.is_symlink():
            raise ValueError("Executor process history path must be absolute and must not be a symlink.")
        parent = path.parent
        if parent.is_symlink() or not parent.is_dir():
            raise ValueError("Executor process history directory must already exist.")
        parent_info = parent.stat(follow_symlinks=False)
        if parent_info.st_uid != os.geteuid() or stat.S_IMODE(parent_info.st_mode) != 0o700:
            raise PermissionError("Executor process history directory must be Executor-owned with mode 0700.")
        reject_extended_acl(parent, "Executor process history directory")
        try:
            info = path.lstat()
        except FileNotFoundError:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.close(fd)
            info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            raise PermissionError("Executor process history database must be a private Executor-owned regular file.")
        reject_extended_acl(path, "Executor process history database")
        self._db = sqlite3.connect(path, timeout=5, check_same_thread=False, isolation_level=None)
        with self._db_lock:
            self._db.execute("PRAGMA journal_mode=DELETE")
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.execute("CREATE TABLE IF NOT EXISTS process_history (process_id TEXT PRIMARY KEY, project TEXT NOT NULL, script TEXT NOT NULL, package_manager TEXT NOT NULL, pid INTEGER, started_at TEXT NOT NULL, status TEXT NOT NULL, exit_code INTEGER, next_sequence INTEGER NOT NULL)")
            self._db.execute("CREATE TABLE IF NOT EXISTS process_output (process_id TEXT NOT NULL, sequence INTEGER NOT NULL, line TEXT NOT NULL, PRIMARY KEY (process_id, sequence), FOREIGN KEY (process_id) REFERENCES process_history(process_id) ON DELETE CASCADE)")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = self._db.execute("SELECT process_id, next_sequence FROM process_history WHERE status IN ('running', 'stopping')").fetchall()
                for process_id, sequence in rows:
                    self._db.execute("INSERT INTO process_output (process_id, sequence, line) VALUES (?, ?, ?)", (process_id, sequence, "Executor restarted; the previous managed process was interrupted."))
                    self._db.execute("UPDATE process_history SET status='failed', exit_code=255, next_sequence=? WHERE process_id=?", (sequence + 1, process_id))
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def _persist_record(self, record: _ProcessRecord) -> None:
        if self._db is None:
            return
        with self._db_lock:
            self._db.execute("INSERT INTO process_history (process_id, project, script, package_manager, pid, started_at, status, exit_code, next_sequence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (record.process_id, record.project, record.script, record.package_manager, record.process.pid, record.started_at_utc, record.status, record.exit_code, record.next_sequence))

    def _persist_line(self, record: _ProcessRecord, sequence: int, line: str) -> None:
        if self._db is None:
            return
        with self._db_lock:
            self._db.execute("INSERT INTO process_output (process_id, sequence, line) VALUES (?, ?, ?)", (record.process_id, sequence, line))
            self._db.execute("DELETE FROM process_output WHERE process_id=? AND sequence<=?", (record.process_id, sequence - _MAX_LINES))
            self._db.execute("UPDATE process_history SET next_sequence=? WHERE process_id=?", (record.next_sequence, record.process_id))

    def _persist_status(self, record: _ProcessRecord) -> None:
        if self._db is None:
            return
        with self._db_lock:
            self._db.execute("UPDATE process_history SET status=?, exit_code=?, next_sequence=? WHERE process_id=?", (record.status, record.exit_code, record.next_sequence, record.process_id))

    def _read_history(self, process_id: str, project: Path, after_sequence: int) -> dict[str, Any]:
        if self._db is None:
            raise PermissionError("Proses tidak ditemukan untuk proyek ini.")
        project_path = str(Path(project).resolve(strict=True))
        with self._db_lock:
            row = self._db.execute("SELECT project, status, exit_code, next_sequence FROM process_history WHERE process_id=?", (process_id,)).fetchone()
            if row is None or row[0] != project_path:
                raise PermissionError("Proses tidak ditemukan untuk proyek ini.")
            lines = self._db.execute("SELECT sequence, line FROM process_output WHERE process_id=? AND sequence>? ORDER BY sequence", (process_id, after_sequence)).fetchall()
            first = self._db.execute("SELECT MIN(sequence) FROM process_output WHERE process_id=?", (process_id,)).fetchone()[0]
        return {"process_id": process_id, "status": row[1], "exit_code": row[2], "lines": [{"sequence": seq, "line": line} for seq, line in lines], "next_sequence": row[3] - 1, "truncated": first is not None and after_sequence < first - 1}

    def _history_list(self, project: Path | None) -> list[dict[str, Any]]:
        if self._db is None:
            return []
        query = "SELECT process_id, project, script, package_manager, pid, started_at, status, exit_code FROM process_history"
        params: tuple[Any, ...] = ()
        if project is not None:
            query += " WHERE project=?"
            params = (str(Path(project).resolve(strict=True)),)
        query += " ORDER BY started_at DESC LIMIT ?"
        params = (*params, _MAX_HISTORY)
        with self._db_lock:
            rows = self._db.execute(query, params).fetchall()
        return [{"process_id": r[0], "project": Path(r[1]).name, "script": r[2], "package_manager": r[3], "pid": r[4], "started_at": r[5], "started_at_monotonic": None, "status": r[6], "exit_code": r[7]} for r in rows]

    def start(self, *, project: Path, argv: list[str], environment: dict[str, str], script: str = "", package_manager: str = "") -> dict[str, Any]:
        project = Path(project).resolve(strict=True)
        if not project.is_dir() or not isinstance(argv, list) or not argv:
            raise ValueError("Proyek atau argumen proses tidak valid.")
        if any(not isinstance(part, str) or not part or "\x00" in part for part in argv):
            raise ValueError("Argumen proses tidak valid.")
        with self._lock:
            active = sum(record.status in {"running", "stopping"} for record in self._records.values())
            if active >= self.max_active:
                raise RuntimeError("Batas proses aktif executor tercapai.")
            execution_argv = (
                self.command_builder(argv, project, environment)
                if self.command_builder is not None else argv
            )
            if not isinstance(execution_argv, list) or not execution_argv:
                raise RuntimeError("Executor command sandbox returned invalid argv.")
            process = subprocess.Popen(
                execution_argv,
                cwd=project,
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
                started_at=now,
                deadline=now + self.max_runtime_seconds,
            )
            try:
                self._persist_record(record)
            except Exception:
                self._terminate_group(record, signal.SIGKILL)
                process.wait()
                raise
            self._records[process_id] = record
            self._trim_history_locked()
            record.reader = threading.Thread(target=self._drain, args=(record,), daemon=True, name=f"nexbridge-output-{process_id[:8]}")
            record.reader.start()
            record.watcher = threading.Thread(target=self._watch, args=(record,), daemon=True, name=f"nexbridge-watch-{process_id[:8]}")
            record.watcher.start()
            return self._public(record)

    def _append(self, record: _ProcessRecord, line: str) -> None:
        line = line[:_MAX_LINE_CHARS]
        with record.lock:
            sequence = record.next_sequence
            record.next_sequence += 1
            record.output.append((sequence, line))
            self._persist_line(record, sequence, line)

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
        self._persist_status(record)

    @staticmethod
    def _terminate_group(record: _ProcessRecord, sig: int) -> None:
        try:
            os.killpg(record.process.pid, sig)
        except ProcessLookupError:
            pass

    def read(self, *, process_id: str, project: Path, after_sequence: int = 0) -> dict[str, Any]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("Cursor output tidak valid.")
        with self._lock:
            record = self._records.get(process_id)
        if record is None:
            return self._read_history(process_id, project, after_sequence)
        if record.project != str(Path(project).resolve(strict=True)):
            raise PermissionError("Proses tidak ditemukan untuk proyek ini.")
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
            self._persist_status(record)
            return self._public(record)

    def list(self, *, project: Path | None = None) -> list[dict[str, Any]]:
        with self._lock:
            records = list(self._records.values())
        if project is not None:
            project_path = str(Path(project).resolve(strict=True))
            records = [item for item in records if item.project == project_path]
        merged = {item["process_id"]: item for item in self._history_list(project)}
        merged.update({item["process_id"]: self._public(item) for item in records})
        return sorted(merged.values(), key=lambda item: item.get("started_at") or "", reverse=True)[:_MAX_HISTORY]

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
        completed = sorted(
            (item for item in self._records.values() if item.status not in {"running", "stopping"}),
            key=lambda item: item.started_at,
        )
        for item in completed[: max(0, len(self._records) - _MAX_HISTORY)]:
            self._records.pop(item.process_id, None)
        if self._db is not None:
            with self._db_lock:
                self._db.execute("DELETE FROM process_history WHERE process_id NOT IN (SELECT process_id FROM process_history ORDER BY CASE WHEN status IN ('running', 'stopping') THEN 0 ELSE 1 END, started_at DESC LIMIT ?)", (_MAX_HISTORY,))
                self._db.execute("DELETE FROM process_output WHERE process_id NOT IN (SELECT process_id FROM process_history)")
        if self._db is not None:
            with self._db_lock:
                self._db.execute(
                    "DELETE FROM process_history WHERE process_id NOT IN (SELECT process_id FROM process_history ORDER BY CASE WHEN status IN ('running', 'stopping') THEN 0 ELSE 1 END, started_at DESC LIMIT ?)",
                    (_MAX_HISTORY,),
                )
                self._db.execute("DELETE FROM process_output WHERE process_id NOT IN (SELECT process_id FROM process_history)")

    @staticmethod
    def _public(record: _ProcessRecord) -> dict[str, Any]:
        return {
            "process_id": record.process_id,
            "project": Path(record.project).name,
            "script": record.script,
            "package_manager": record.package_manager,
            "pid": record.process.pid,
            "started_at_monotonic": record.started_at,
            "started_at": record.started_at_utc,
            "status": record.status,
            "exit_code": record.exit_code,
        }

    def shutdown(self) -> None:
        with self._lock:
            active = [item for item in self._records.values() if item.status in {"running", "stopping"}]
        for record in active:
            with record.lock:
                record.stop_requested = True
                record.status = "stopping"
            self._persist_status(record)
            self._terminate_group(record, signal.SIGTERM)
        for record in active:
            try:
                record.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._terminate_group(record, signal.SIGKILL)
                record.process.wait()
            if record.reader is not None:
                record.reader.join(timeout=5)
            if record.watcher is not None:
                record.watcher.join(timeout=5)
            with record.lock:
                record.exit_code = record.process.returncode
                record.status = "stopped"
            self._persist_status(record)
        if self._db is not None:
            with self._db_lock:
                self._db.close()
                self._db = None
