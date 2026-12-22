from __future__ import annotations

import json
import os
import re
import secrets
import signal
import sqlite3
import stat
import subprocess
import threading
import time
from contextlib import closing
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from .workspace_process_identity import WorkspaceProcessIdentity
from .workspace_process_launcher import signal_workspace_process, start_workspace_process

_MAX_ACTIVE = 8
_MAX_LINES = 100
_MAX_LINE_CHARS = 3000
_MAX_RUNTIME_SECONDS = 24 * 60 * 60
_PROCESS_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


@dataclass
class _WorkspaceRecord:
    process_id: str
    identity: WorkspaceProcessIdentity
    script: str
    package_manager: str
    process: subprocess.Popen[bytes] | None
    pid: int
    started_at: float
    deadline: float
    scope_managed: bool = False
    output: deque[tuple[int, str]] = field(default_factory=lambda: deque(maxlen=_MAX_LINES))
    next_sequence: int = 1
    status: str = "running"
    exit_code: int | None = None
    stop_requested: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    reader: threading.Thread | None = None
    watcher: threading.Thread | None = None
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class WorkspaceProcessTable:
    """Managed process table with optional durable, workspace-bound restart history."""

    def __init__(
        self,
        *,
        max_active: int = _MAX_ACTIVE,
        max_runtime_seconds: int = _MAX_RUNTIME_SECONDS,
        history_path: Path | None = None,
    ):
        if type(max_active) is not int or not 1 <= max_active <= _MAX_ACTIVE:
            raise ValueError("Workspace process active limit is invalid.")
        if type(max_runtime_seconds) is not int or not 1 <= max_runtime_seconds <= _MAX_RUNTIME_SECONDS:
            raise ValueError("Workspace process runtime limit is invalid.")
        self.max_active = max_active
        self.max_runtime_seconds = max_runtime_seconds
        self.history_path = Path(history_path) if history_path is not None else None
        self._records: dict[str, _WorkspaceRecord] = {}
        self._lock = threading.RLock()
        self._db_lock = threading.RLock()
        if self.history_path is not None:
            self._initialize_history()
            self._load_history()

    def _initialize_history(self) -> None:
        path = self.history_path
        if path is None or not path.is_absolute() or path.is_symlink():
            raise ValueError("Workspace process history path must be absolute and must not be a symlink.")
        parent = path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent_info = parent.lstat()
        if (
            not stat.S_ISDIR(parent_info.st_mode)
            or parent_info.st_uid != os.geteuid()
            or stat.S_IMODE(parent_info.st_mode) != 0o700
        ):
            raise PermissionError("Workspace process history directory must be private and Executor-owned.")
        if path.exists():
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise PermissionError("Workspace process history database is not a trusted regular file.")
            os.chmod(path, 0o600)
        previous_umask = os.umask(0o077)
        try:
            with closing(sqlite3.connect(path, timeout=5)) as database, database:
                database.execute("PRAGMA journal_mode=DELETE")
                database.execute("PRAGMA synchronous=FULL")
                database.execute("PRAGMA trusted_schema=OFF")
                database.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workspace_processes (
                        process_id TEXT PRIMARY KEY,
                        workspace_id TEXT NOT NULL,
                        project_id TEXT NOT NULL,
                        snapshot_id TEXT NOT NULL,
                        snapshot_digest TEXT NOT NULL,
                        source_generation TEXT NOT NULL,
                        script TEXT NOT NULL,
                        package_manager TEXT NOT NULL,
                        pid INTEGER NOT NULL,
                        scope_managed INTEGER NOT NULL DEFAULT 0,
                        started_at_utc TEXT NOT NULL,
                        status TEXT NOT NULL,
                        exit_code INTEGER,
                        output_json TEXT NOT NULL,
                        next_sequence INTEGER NOT NULL
                    )
                    """
                )
                columns = {row[1] for row in database.execute("PRAGMA table_info(workspace_processes)")}
                if "scope_managed" not in columns:
                    database.execute("ALTER TABLE workspace_processes ADD COLUMN scope_managed INTEGER NOT NULL DEFAULT 0")
                check = database.execute("PRAGMA quick_check").fetchone()
                if check is None or check[0] != "ok":
                    raise RuntimeError("Workspace process history database integrity check failed.")
        except sqlite3.Error as exc:
            raise RuntimeError("Workspace process history database could not be initialized.") from exc
        finally:
            os.umask(previous_umask)
        os.chmod(path, 0o600)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
            raise PermissionError("Workspace process history database permissions are not private.")

    def _load_history(self) -> None:
        if self.history_path is None:
            return
        try:
            with closing(sqlite3.connect(self.history_path, timeout=5)) as database, database:
                rows = database.execute(
                    """
                    SELECT process_id, workspace_id, project_id, snapshot_id,
                           snapshot_digest, source_generation, script,
                           package_manager, pid, scope_managed, started_at_utc, status,
                           exit_code, output_json, next_sequence
                    FROM workspace_processes
                    """
                ).fetchall()
        except sqlite3.Error as exc:
            raise RuntimeError("Workspace process history could not be read.") from exc
        for row in rows:
            (
                process_id, workspace_id, project_id, snapshot_id,
                snapshot_digest, source_generation, script, package_manager,
                pid, scope_managed, started_at_utc, status, exit_code, output_json, next_sequence,
            ) = row
            if (
                not isinstance(process_id, str)
                or not _PROCESS_ID.fullmatch(process_id)
                or type(pid) is not int
                or pid < 0
                or (pid == 0 and (status not in {"starting", "failed", "interrupted"} or scope_managed != 1))
                or type(scope_managed) is not int
                or scope_managed not in {0, 1}
                or not isinstance(status, str)
                or status not in {"starting", "running", "stopping", "completed", "failed", "stopped", "interrupted"}
                or type(next_sequence) is not int
                or next_sequence < 1
            ):
                raise RuntimeError("Workspace process history contains invalid identity or state.")
            try:
                identity = WorkspaceProcessIdentity(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    snapshot_digest=snapshot_digest,
                    source_generation=source_generation,
                )
                stored_output = json.loads(output_json)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise RuntimeError("Workspace process history contains invalid workspace or output data.") from exc
            if not isinstance(stored_output, list) or len(stored_output) > _MAX_LINES:
                raise RuntimeError("Workspace process history output ring buffer is invalid.")
            output: deque[tuple[int, str]] = deque(maxlen=_MAX_LINES)
            for item in stored_output:
                if (
                    not isinstance(item, dict)
                    or type(item.get("sequence")) is not int
                    or item["sequence"] < 1
                    or not isinstance(item.get("line"), str)
                    or len(item["line"]) > _MAX_LINE_CHARS + 32
                ):
                    raise RuntimeError("Workspace process history output entry is invalid.")
                output.append((item["sequence"], item["line"]))
            if status in {"starting", "running", "stopping"} and not scope_managed:
                raise RuntimeError("Legacy active workspace process has no verifiable systemd scope identity; recovery is blocked.")
            if scope_managed and status in {"starting", "running", "stopping", "failed", "interrupted"}:
                try:
                    # Retry cleanup for every state that may represent an
                    # unconfirmed stop. Completed/stopped records are only
                    # written after the watcher/stop path confirms SIGKILL.
                    signal_workspace_process(process_id, signal.SIGKILL)
                except (OSError, RuntimeError) as exc:
                    raise RuntimeError("Workspace systemd scope could not be cleaned up during recovery.") from exc
            recovered_status = "interrupted" if status in {"starting", "running", "stopping"} else status
            record = _WorkspaceRecord(
                process_id=process_id,
                identity=identity,
                script=script,
                package_manager=package_manager,
                process=None,
                pid=pid,
                started_at=time.monotonic(),
                deadline=time.monotonic() + self.max_runtime_seconds,
                scope_managed=bool(scope_managed),
                output=output,
                next_sequence=next_sequence,
                status=recovered_status,
                exit_code=None if recovered_status == "interrupted" else exit_code,
                started_at_utc=started_at_utc,
            )
            self._records[process_id] = record
            if recovered_status != status:
                self._persist_record(record)

    def _persist_record(self, record: _WorkspaceRecord) -> None:
        if self.history_path is None:
            return

        try:
            # Serialize snapshot creation and database writes together.
            # Lock order: _db_lock -> record.lock.
            with self._db_lock:
                with record.lock:
                    identity = record.identity
                    output = [
                        {"sequence": sequence, "line": line}
                        for sequence, line in record.output
                    ]
                    values = (
                        record.process_id,
                        identity.workspace_id,
                        identity.project_id,
                        identity.snapshot_id,
                        identity.snapshot_digest,
                        identity.source_generation,
                        record.script,
                        record.package_manager,
                        record.pid,
                        int(record.scope_managed),
                        record.started_at_utc,
                        record.status,
                        record.exit_code,
                        json.dumps(output, ensure_ascii=False, separators=(",", ":")),
                        record.next_sequence,
                    )

                with closing(sqlite3.connect(
                    self.history_path,
                    timeout=5,
                    isolation_level=None,
                )) as database, database:
                    database.execute("PRAGMA synchronous=FULL")
                    database.execute("BEGIN IMMEDIATE")
                    database.execute(
                        """
                        INSERT INTO workspace_processes (
                            process_id, workspace_id, project_id, snapshot_id,
                            snapshot_digest, source_generation, script,
                            package_manager, pid, scope_managed, started_at_utc, status,
                            exit_code, output_json, next_sequence
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(process_id) DO UPDATE SET
                            workspace_id=excluded.workspace_id,
                            project_id=excluded.project_id,
                            snapshot_id=excluded.snapshot_id,
                            snapshot_digest=excluded.snapshot_digest,
                            source_generation=excluded.source_generation,
                            script=excluded.script,
                            package_manager=excluded.package_manager,
                            pid=excluded.pid,
                            scope_managed=excluded.scope_managed,
                            started_at_utc=excluded.started_at_utc,
                            status=excluded.status,
                            exit_code=excluded.exit_code,
                            output_json=excluded.output_json,
                            next_sequence=excluded.next_sequence
                        """,
                        values,
                    )
                    database.execute("COMMIT")
        except sqlite3.Error as exc:
            raise RuntimeError(
                "Workspace process history write failed closed."
            ) from exc

    def start(
        self,
        *,
        identity: WorkspaceProcessIdentity,
        workspace_fd: int,
        argv: Sequence[str],
        environment: Mapping[str, str],
        script: str = "",
        package_manager: str = "",
    ) -> dict[str, object]:
        if not isinstance(identity, WorkspaceProcessIdentity):
            raise ValueError("Workspace process identity is required.")
        if type(workspace_fd) is not int or workspace_fd < 3:
            raise ValueError("Workspace directory descriptor is invalid.")
        with self._lock:
            if sum(r.status in {"starting", "running", "stopping"} for r in self._records.values()) >= self.max_active:
                raise RuntimeError("Workspace process active limit reached.")

            process_id = secrets.token_urlsafe(18)
            now = time.monotonic()
            # Persist the recovery key before invoking the privileged launcher.
            # If the Agent exits during startup, the next instance can still
            # identify and clean the deterministic systemd scope.
            record = _WorkspaceRecord(
                process_id=process_id,
                identity=identity,
                script=script,
                package_manager=package_manager,
                process=None,
                pid=0,
                started_at=now,
                deadline=now + self.max_runtime_seconds,
                scope_managed=True,
                status="starting",
            )
            self._records[process_id] = record
            try:
                self._persist_record(record)
            except Exception:
                self._records.pop(process_id, None)
                raise

            try:
                process = start_workspace_process(
                    workspace_fd=workspace_fd,
                    argv=argv,
                    environment=environment,
                    process_id=process_id,
                )
            except Exception:
                with record.lock:
                    record.status = "failed"
                try:
                    self._persist_record(record)
                except RuntimeError:
                    # Keep the durable starting reservation. Recovery will
                    # retry idempotent scope cleanup before serving work.
                    pass
                raise

            with record.lock:
                record.process = process
                record.pid = process.pid
                record.scope_managed = bool(getattr(process, "scope_unit", None))
                record.status = "running"

            try:
                self._persist_record(record)
            except Exception as start_error:
                cleanup_error: Exception | None = None
                cleanup_deadline = time.monotonic() + 5
                while process.poll() is None and time.monotonic() < cleanup_deadline:
                    try:
                        self._signal_record(record, signal.SIGKILL)
                    except (OSError, RuntimeError) as exc:
                        cleanup_error = exc
                    else:
                        cleanup_error = None
                    remaining = cleanup_deadline - time.monotonic()
                    try:
                        process.wait(timeout=min(0.2, max(0.0, remaining)))
                    except subprocess.TimeoutExpired:
                        continue
                if record.scope_managed or process.poll() is None:
                    try:
                        # Repeat after the launcher exits to cover the race
                        # where systemd has not yet finished registering it.
                        self._signal_record(record, signal.SIGKILL)
                    except (OSError, RuntimeError) as exc:
                        cleanup_error = exc
                    else:
                        cleanup_error = None
                if process.poll() is None or cleanup_error is not None:
                    with record.lock:
                        record.status = "failed"
                        record.exit_code = process.poll()
                    try:
                        self._persist_record(record)
                    except RuntimeError:
                        pass
                    raise RuntimeError(
                        "Workspace process startup failed and scope cleanup could not be confirmed."
                    ) from (cleanup_error or start_error)
                with record.lock:
                    record.status = "failed"
                    record.exit_code = process.returncode
                try:
                    self._persist_record(record)
                except RuntimeError:
                    pass
                raise

            record.reader = threading.Thread(target=self._drain, args=(record,), daemon=True)
            record.reader.start()
            record.watcher = threading.Thread(target=self._watch, args=(record,), daemon=True)
            record.watcher.start()
            return self._public(record)

    def _append(self, record: _WorkspaceRecord, line: str) -> None:
        with record.lock:
            record.output.append((record.next_sequence, line))
            record.next_sequence += 1
        self._persist_record(record)

    @staticmethod
    def _decode_output_line(raw: bytes) -> str:
        line = raw.decode("utf-8", errors="replace").rstrip("\r")
        if len(line) > _MAX_LINE_CHARS:
            return line[:_MAX_LINE_CHARS] + " … [line truncated]"
        return line

    def _drain(self, record: _WorkspaceRecord) -> None:
        process = record.process
        stream = process.stdout if process is not None else None
        if stream is None:
            return
        pending = bytearray()
        discarding_oversized_line = False
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                if discarding_oversized_line:
                    _, separator, remainder = chunk.partition(b"\n")
                    if not separator:
                        continue
                    discarding_oversized_line = False
                    chunk = remainder
                pending.extend(chunk)
                while b"\n" in pending:
                    raw, _, remainder = pending.partition(b"\n")
                    pending = bytearray(remainder)
                    self._append(record, self._decode_output_line(raw))
                if len(pending) > 16 * 1024:
                    truncated = self._decode_output_line(bytes(pending[:_MAX_LINE_CHARS]))
                    self._append(record, truncated + " … [line truncated]")
                    pending.clear()
                    discarding_oversized_line = True
            if pending and not discarding_oversized_line:
                self._append(record, self._decode_output_line(bytes(pending)))
        except Exception:
            # Publish failure before attempting cleanup: signalling or history
            # failures must not prevent the in-memory terminal state.
            with record.lock:
                record.status = "failed"

            try:
                self._signal_record(record, signal.SIGKILL)
            except (OSError, RuntimeError):
                pass

            try:
                self._persist_record(record)
            except RuntimeError:
                pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    @staticmethod
    def _signal_group(record: _WorkspaceRecord, sig: int) -> None:
        try:
            os.killpg(record.pid, sig)
        except ProcessLookupError:
            pass

    def _signal_record(self, record: _WorkspaceRecord, sig: int) -> None:
        if getattr(record, "scope_managed", False):
            signal_workspace_process(record.process_id, sig)
        else:
            self._signal_group(record, sig)

    def _watch(self, record: _WorkspaceRecord) -> None:
        process = record.process
        if process is None:
            return
        timed_out = False
        try:
            code = process.wait(timeout=max(0.0, record.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                self._signal_record(record, signal.SIGKILL)
            except (OSError, RuntimeError):
                # Keep the timeout terminal even when signal delivery fails.
                pass
            try:
                code = process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with record.lock:
                    record.status = "failed"
                    record.exit_code = process.poll()
                try:
                    self._persist_record(record)
                except RuntimeError:
                    pass
                return
        if getattr(record, "scope_managed", False):
            try:
                self._signal_record(record, signal.SIGKILL)
            except (OSError, RuntimeError):
                with record.lock:
                    record.status = "failed"
        if record.reader is not None:
            record.reader.join(timeout=5)
            if record.reader.is_alive():
                with record.lock:
                    record.status = "failed"
        with record.lock:
            record.exit_code = code
            if record.status != "failed":
                record.status = (
                    "failed"
                    if timed_out
                    else ("stopped" if record.stop_requested else ("completed" if code == 0 else "failed"))
                )
        try:
            self._persist_record(record)
        except RuntimeError:
            # Keep the terminal state available in memory if durable history
            # fails. The persistence failure must not escape the daemon watcher.
            pass

    def _get(self, process_id: str, identity: WorkspaceProcessIdentity) -> _WorkspaceRecord:
        if not isinstance(identity, WorkspaceProcessIdentity):
            raise ValueError("Workspace process identity is required.")
        with self._lock:
            record = self._records.get(process_id)
        if record is None or record.identity != identity:
            raise PermissionError("Process does not belong to this workspace identity.")
        return record

    def read(self, *, process_id: str, identity: WorkspaceProcessIdentity, after_sequence: int = 0) -> dict[str, object]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("Output cursor is invalid.")
        record = self._get(process_id, identity)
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

    def stop(self, *, process_id: str, identity: WorkspaceProcessIdentity, grace_seconds: float = 3.0) -> dict[str, object]:
        if not isinstance(grace_seconds, (int, float)) or not 0 <= grace_seconds <= 10:
            raise ValueError("Stop grace period is invalid.")
        record = self._get(process_id, identity)
        process = record.process
        if process is None:
            return self._public(record)

        with record.lock:
            if process.poll() is not None and not getattr(record, "scope_managed", False):
                return self._public(record)

            record.stop_requested = True
            if record.status != "failed":
                record.status = "stopping"

        # Signal first: a history failure must not leave the child running.
        signal_error: Exception | None = None
        try:
            self._signal_record(record, signal.SIGTERM)
        except (OSError, RuntimeError) as exc:
            signal_error = exc

        try:
            self._persist_record(record)
        except RuntimeError:
            # Continue process cleanup even when the intermediate history
            # update fails. The final write below remains authoritative.
            pass

        try:
            process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            try:
                self._signal_record(record, signal.SIGKILL)
            except (OSError, RuntimeError) as exc:
                signal_error = signal_error or exc
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(
                    "Workspace process did not exit after forced termination."
                ) from exc

        if getattr(record, "scope_managed", False):
            try:
                self._signal_record(record, signal.SIGKILL)
                process.wait(timeout=5)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                signal_error = exc
            else:
                # A successful whole-scope SIGKILL supersedes a failed TERM
                # request: cleanup has now been positively confirmed.
                signal_error = None

        current_thread = threading.current_thread()
        for worker in (record.reader, record.watcher):
            if worker is not None and worker is not current_thread:
                worker.join(timeout=5)
                if worker.is_alive():
                    raise RuntimeError("Workspace process worker did not stop.")

        with record.lock:
            record.exit_code = process.returncode
            if signal_error is not None or record.status == "failed":
                record.status = "failed"
            else:
                record.status = "stopped"

        self._persist_record(record)
        if signal_error is not None:
            raise RuntimeError("Workspace process scope cleanup could not be confirmed.") from signal_error
        return self._public(record)

    def list(self, *, identity: WorkspaceProcessIdentity) -> list[dict[str, object]]:
        if not isinstance(identity, WorkspaceProcessIdentity):
            raise ValueError("Workspace process identity is required.")
        with self._lock:
            records = [r for r in self._records.values() if r.identity == identity]
        return sorted((self._public(r) for r in records), key=lambda item: str(item["started_at"]), reverse=True)

    @staticmethod
    def _public(record: _WorkspaceRecord) -> dict[str, object]:
        return {
            "process_id": record.process_id,
            "workspace_id": record.identity.workspace_id,
            "script": record.script,
            "package_manager": record.package_manager,
            "pid": record.pid,
            "started_at": record.started_at_utc,
            "status": record.status,
            "exit_code": record.exit_code,
        }

    def shutdown(self) -> None:
        with self._lock:
            active = [
                record
                for record in self._records.values()
                if record.status in {"running", "stopping"}
                or (record.process is not None and record.process.poll() is None)
                # Retry unconfirmed managed scopes even if the launcher
                # leader has already exited; skip terminal records whose
                # whole-scope cleanup was previously confirmed.
                or (
                    getattr(record, "scope_managed", False)
                    and record.status in {"starting", "running", "stopping", "failed", "interrupted"}
                )
            ]

        failures: list[str] = []

        def persist(record: _WorkspaceRecord, phase: str) -> None:
            try:
                self._persist_record(record)
            except RuntimeError as exc:
                failures.append(f"{record.process_id}: {phase}: {exc}")

        for record in active:
            process = record.process
            if process is None:
                if getattr(record, "scope_managed", False):
                    try:
                        self._signal_record(record, signal.SIGKILL)
                    except (OSError, RuntimeError) as exc:
                        failures.append(f"{record.process_id}: recovery scope cleanup: {exc}")
                with record.lock:
                    if record.status not in {"failed", "completed"}:
                        record.status = "interrupted"
                    record.exit_code = None
                persist(record, "persist interrupted state")
                continue

            with record.lock:
                if record.status in {"running", "stopping"}:
                    record.stop_requested = True
                    record.status = "stopping"

            persist(record, "persist stopping state")

            try:
                self._signal_record(record, signal.SIGTERM)
            except (OSError, RuntimeError) as exc:
                failures.append(f"{record.process_id}: SIGTERM: {exc}")

        for record in active:
            process = record.process
            if process is None:
                continue

            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    self._signal_record(record, signal.SIGKILL)
                except (OSError, RuntimeError) as exc:
                    failures.append(f"{record.process_id}: SIGKILL: {exc}")

                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    failures.append(
                        f"{record.process_id}: process remained alive after SIGKILL."
                    )
                    continue
            except OSError as exc:
                failures.append(f"{record.process_id}: process wait: {exc}")
                continue

            if getattr(record, "scope_managed", False):
                try:
                    self._signal_record(record, signal.SIGKILL)
                    process.wait(timeout=5)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    failures.append(f"{record.process_id}: scope cleanup: {exc}")

            current_thread = threading.current_thread()
            workers_stopped = True
            for worker in (record.reader, record.watcher):
                if worker is not None and worker is not current_thread:
                    worker.join(timeout=5)
                    if worker.is_alive():
                        workers_stopped = False
                        failures.append(
                            f"{record.process_id}: {worker.name or 'process worker'} did not stop."
                        )

            with record.lock:
                record.exit_code = process.returncode
                if record.status not in {"failed", "completed"}:
                    record.status = "interrupted"

            persist(record, "persist final state")

            if not workers_stopped:
                continue

        # Join all workers, including watchers that were already terminal
        # when shutdown began, before the history owner closes its resources.
        with self._lock:
            records = list(self._records.values())

        current_thread = threading.current_thread()
        for record in records:
            for worker in (record.reader, record.watcher):
                if worker is not None and worker is not current_thread:
                    worker.join(timeout=5)
                    if worker.is_alive():
                        failures.append(
                            f"{record.process_id}: {worker.name or 'process worker'} did not stop."
                        )

        if failures:
            details = "; ".join(failures)
            raise RuntimeError(f"Workspace process shutdown was incomplete: {details}")
