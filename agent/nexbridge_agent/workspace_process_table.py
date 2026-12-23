from __future__ import annotations

import json
import os
import re
import secrets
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
from .workspace_process_launcher import start_workspace_process, stop_workspace_scope, workspace_unit_name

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
    unit_name: str
    started_at: float
    deadline: float
    output: deque[tuple[int, str]] = field(default_factory=lambda: deque(maxlen=_MAX_LINES))
    next_sequence: int = 1
    status: str = "running"
    exit_code: int | None = None
    stop_requested: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    reader: threading.Thread | None = None
    watcher: threading.Thread | None = None
    workspace_fd: int | None = None
    scope_stop_lock: threading.Lock = field(default_factory=threading.Lock)
    scope_verified_empty: bool = False
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class WorkspaceProcessTable:
    """Managed process table with optional durable, workspace-bound restart history."""

    def __init__(
        self,
        *,
        max_active: int = _MAX_ACTIVE,
        max_runtime_seconds: int = _MAX_RUNTIME_SECONDS,
        history_path: Path | None = None,
        scopes_reconciled: bool = False,
    ):
        if type(max_active) is not int or not 1 <= max_active <= _MAX_ACTIVE:
            raise ValueError("Workspace process active limit is invalid.")
        if type(max_runtime_seconds) is not int or not 1 <= max_runtime_seconds <= _MAX_RUNTIME_SECONDS:
            raise ValueError("Workspace process runtime limit is invalid.")
        if type(scopes_reconciled) is not bool:
            raise ValueError("Workspace scope reconciliation state is invalid.")
        self.max_active = max_active
        self.max_runtime_seconds = max_runtime_seconds
        self.scopes_reconciled = scopes_reconciled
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
                        started_at_utc TEXT NOT NULL,
                        status TEXT NOT NULL,
                        exit_code INTEGER,
                        output_json TEXT NOT NULL,
                        next_sequence INTEGER NOT NULL,
                        unit_name TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                columns = {row[1] for row in database.execute("PRAGMA table_info(workspace_processes)")}
                if "unit_name" not in columns:
                    database.execute("ALTER TABLE workspace_processes ADD COLUMN unit_name TEXT NOT NULL DEFAULT ''")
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
                           package_manager, pid, started_at_utc, status,
                           exit_code, output_json, next_sequence, unit_name
                    FROM workspace_processes
                    """
                ).fetchall()
        except sqlite3.Error as exc:
            raise RuntimeError("Workspace process history could not be read.") from exc
        for row in rows:
            (
                process_id, workspace_id, project_id, snapshot_id,
                snapshot_digest, source_generation, script, package_manager,
                pid, started_at_utc, status, exit_code, output_json, next_sequence, unit_name,
            ) = row
            if (
                not isinstance(process_id, str)
                or not _PROCESS_ID.fullmatch(process_id)
                or type(pid) is not int
                or pid <= 0
                or not isinstance(status, str)
                or status not in {"running", "stopping", "completed", "failed", "stopped", "interrupted"}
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
            recovered_status = (
                "interrupted"
                if self.scopes_reconciled and status in {"running", "stopping"}
                else ("stopping" if status in {"running", "stopping"} else status)
            )
            record = _WorkspaceRecord(
                process_id=process_id,
                identity=identity,
                script=script,
                package_manager=package_manager,
                process=None,
                pid=pid,
                started_at=time.monotonic(),
                deadline=time.monotonic() + self.max_runtime_seconds,
                output=output,
                next_sequence=next_sequence,
                status=recovered_status,
                exit_code=None if recovered_status == "interrupted" else exit_code,
                started_at_utc=started_at_utc,
                unit_name=unit_name or workspace_unit_name(process_id),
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
                        record.started_at_utc,
                        record.status,
                        record.exit_code,
                        json.dumps(output, ensure_ascii=False, separators=(",", ":")),
                        record.next_sequence,
                        record.unit_name,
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
                            package_manager, pid, started_at_utc, status,
                            exit_code, output_json, next_sequence, unit_name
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
                            started_at_utc=excluded.started_at_utc,
                            status=excluded.status,
                            exit_code=excluded.exit_code,
                            output_json=excluded.output_json,
                            next_sequence=excluded.next_sequence,
                            unit_name=excluded.unit_name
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
            if sum(r.status in {"running", "stopping"} for r in self._records.values()) >= self.max_active:
                raise RuntimeError("Workspace process active limit reached.")
            process_id = secrets.token_urlsafe(18)
            unit_name = workspace_unit_name(process_id)
            pinned_workspace_fd = os.dup(workspace_fd)
            try:
                process = start_workspace_process(
                    workspace_fd=pinned_workspace_fd,
                    argv=argv,
                    environment=environment,
                    process_id=process_id,
                )
            except Exception:
                os.close(pinned_workspace_fd)
                raise
            now = time.monotonic()
            record = _WorkspaceRecord(
                process_id=process_id,
                identity=identity,
                script=script,
                package_manager=package_manager,
                process=process,
                pid=process.pid,
                unit_name=unit_name,
                started_at=now,
                deadline=now + self.max_runtime_seconds,
                workspace_fd=pinned_workspace_fd,
            )
            self._records[record.process_id] = record
            try:
                self._persist_record(record)
            except Exception as history_error:
                try:
                    self._stop_scope(record)
                    if process.stdout is not None:
                        process.stdout.close()
                    process.wait(timeout=5)
                except Exception as cleanup_error:
                    with record.lock:
                        record.status = "stopping"
                    raise RuntimeError(
                        "Workspace history failed and scope cleanup could not be verified."
                    ) from cleanup_error
                self._records.pop(record.process_id, None)
                raise history_error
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
            try:
                self._stop_scope(record)
            except Exception:
                # Keep a non-terminal state when the root helper cannot prove
                # the complete scope is empty.
                with record.lock:
                    record.status = "stopping"
            else:
                with record.lock:
                    record.status = "failed"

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
    def _stop_scope(record: _WorkspaceRecord, *, grace_seconds: float = 3.0) -> None:
        with record.scope_stop_lock:
            if record.scope_verified_empty:
                return
            if record.workspace_fd is None:
                raise RuntimeError(
                    "Workspace scope cannot be stopped without its authenticated workspace descriptor."
                )
            stop_workspace_scope(record.workspace_fd, process_id=record.process_id, grace_seconds=grace_seconds)
            record.scope_verified_empty = True
            descriptor = record.workspace_fd
            record.workspace_fd = None
            try:
                os.close(descriptor)
            except OSError:
                pass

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
                self._stop_scope(record)
                code = process.wait(timeout=5)
            except Exception:
                with record.lock:
                    record.status = "stopping"
                    record.exit_code = process.poll()
                try:
                    self._persist_record(record)
                except RuntimeError:
                    pass
                return
        try:
            # The systemd-run client may exit while descendants remain in its
            # scope. Only the root helper can establish that the cgroup is empty.
            self._stop_scope(record)
        except Exception:
            with record.lock:
                record.status = "stopping"
                record.exit_code = code
            try:
                self._persist_record(record)
            except RuntimeError:
                pass
            return
        if record.reader is not None:
            record.reader.join(timeout=5)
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

    def has_unverified_scope(self, *, identity: WorkspaceProcessIdentity) -> bool:
        """Report whether this workspace still has a scope not proven empty."""
        if not isinstance(identity, WorkspaceProcessIdentity):
            raise ValueError("Workspace process identity is required.")
        with self._lock:
            records = [record for record in self._records.values() if record.identity == identity]
        for record in records:
            with record.scope_stop_lock:
                if not record.scope_verified_empty:
                    return True
        return False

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
        if isinstance(grace_seconds, bool) or not isinstance(grace_seconds, (int, float)) or not 0 <= grace_seconds <= 10:
            raise ValueError("Stop grace period is invalid.")
        record = self._get(process_id, identity)
        process = record.process
        if process is None:
            return self._public(record)
        if process.poll() is not None and record.scope_verified_empty:
            return self._public(record)

        with record.lock:
            failed_before_stop = (
                record.status == "failed"
                or (record.exit_code is not None and record.exit_code != 0)
            )
            record.stop_requested = True
            record.status = "stopping"

        try:
            self._persist_record(record)
        except RuntimeError:
            # The root-owned stop path is independent of Executor history.
            pass

        self._stop_scope(record, grace_seconds=grace_seconds)
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(
                    "systemd-run client did not exit after its scope became empty."
                ) from exc

        current_thread = threading.current_thread()
        for worker in (record.reader, record.watcher):
            if worker is not None and worker is not current_thread:
                worker.join(timeout=5)
                if worker.is_alive():
                    raise RuntimeError("Workspace process worker did not stop.")

        with record.lock:
            record.exit_code = process.returncode
            record.status = "failed" if failed_before_stop or record.status == "failed" else "stopped"

        self._persist_record(record)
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
            "unit_name": getattr(record, "unit_name", workspace_unit_name(record.process_id)),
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
                with record.lock:
                    if record.status not in {"failed", "completed"}:
                        record.status = "stopping"
                    record.exit_code = None
                failures.append(
                    f"{record.process_id}: restart recovery cannot be marked terminal until the root scope registry is reconciled."
                )
                persist(record, "persist unverified recovered state")
                continue

            with record.lock:
                failed_before_shutdown = (
                    record.status == "failed"
                    or (record.exit_code is not None and record.exit_code != 0)
                )
                record.stop_requested = True
                record.status = "stopping"

            persist(record, "persist stopping state")

            # Ask the root-owned helper to stop the complete registered
            # systemd scope; the Executor process group is not authoritative.
            try:
                self._stop_scope(record)
            except Exception as exc:
                failures.append(f"{record.process_id}: scope stop: {exc}")
                continue

        for record in active:
            process = record.process
            if process is None:
                continue
            if not record.scope_verified_empty:
                # Never publish an interrupted terminal state when root could
                # not verify that every process in the systemd cgroup is gone.
                continue

            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                failures.append(
                    f"{record.process_id}: systemd-run client remained alive after scope stop."
                )
                continue
            except OSError as exc:
                failures.append(f"{record.process_id}: process wait: {exc}")
                continue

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
                if record.status != "failed":
                    record.status = "failed" if failed_before_shutdown else "interrupted"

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
            if (
                record.status in {"running", "stopping"}
                and not record.scope_verified_empty
            ):
                failures.append(
                    f"{record.process_id}: systemd scope cleanup remains unverified."
                )

        if failures:
            details = "; ".join(failures)
            raise RuntimeError(f"Workspace process shutdown was incomplete: {details}")
