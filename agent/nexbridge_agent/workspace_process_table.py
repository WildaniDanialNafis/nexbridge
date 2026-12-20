from __future__ import annotations

import os
import secrets
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Mapping, Sequence

from .workspace_process_identity import WorkspaceProcessIdentity
from .workspace_process_launcher import start_workspace_process

_MAX_ACTIVE = 8
_MAX_LINES = 100
_MAX_LINE_CHARS = 3000
_MAX_RUNTIME_SECONDS = 24 * 60 * 60


@dataclass
class _WorkspaceRecord:
    process_id: str
    identity: WorkspaceProcessIdentity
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
    lock: threading.Lock = field(default_factory=threading.Lock)
    reader: threading.Thread | None = None
    watcher: threading.Thread | None = None
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class WorkspaceProcessTable:
    """In-memory managed-process table keyed only by immutable workspace identity.

    This first integration layer intentionally has no legacy project-path
    fallback or SQLite migration. Durable workspace history is added only
    after the path-free lifecycle contract is established and tested.
    """

    def __init__(self, *, max_active: int = _MAX_ACTIVE, max_runtime_seconds: int = _MAX_RUNTIME_SECONDS):
        if type(max_active) is not int or not 1 <= max_active <= _MAX_ACTIVE:
            raise ValueError("Workspace process active limit is invalid.")
        if type(max_runtime_seconds) is not int or not 1 <= max_runtime_seconds <= _MAX_RUNTIME_SECONDS:
            raise ValueError("Workspace process runtime limit is invalid.")
        self.max_active = max_active
        self.max_runtime_seconds = max_runtime_seconds
        self._records: dict[str, _WorkspaceRecord] = {}
        self._lock = threading.RLock()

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
            process = start_workspace_process(
                workspace_fd=workspace_fd,
                argv=argv,
                environment=environment,
            )
            now = time.monotonic()
            record = _WorkspaceRecord(
                process_id=secrets.token_urlsafe(18),
                identity=identity,
                script=script,
                package_manager=package_manager,
                process=process,
                started_at=now,
                deadline=now + self.max_runtime_seconds,
            )
            self._records[record.process_id] = record
            record.reader = threading.Thread(target=self._drain, args=(record,), daemon=True)
            record.reader.start()
            record.watcher = threading.Thread(target=self._watch, args=(record,), daemon=True)
            record.watcher.start()
            return self._public(record)

    def _append(self, record: _WorkspaceRecord, line: str) -> None:
        with record.lock:
            record.output.append((record.next_sequence, line))
            record.next_sequence += 1

    @staticmethod
    def _decode_output_line(raw: bytes) -> str:
        line = raw.decode("utf-8", errors="replace").rstrip("\r")
        if len(line) > _MAX_LINE_CHARS:
            return line[:_MAX_LINE_CHARS] + " … [line truncated]"
        return line

    def _drain(self, record: _WorkspaceRecord) -> None:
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
                    self._append(record, self._decode_output_line(raw))
                if len(pending) > 16 * 1024:
                    self._append(record, pending[:_MAX_LINE_CHARS].decode("utf-8", errors="replace") + " … [line truncated]")
                    pending.clear()
            if pending:
                self._append(record, self._decode_output_line(bytes(pending)))
        finally:
            stream.close()

    @staticmethod
    def _signal_group(record: _WorkspaceRecord, sig: int) -> None:
        try:
            os.killpg(record.process.pid, sig)
        except ProcessLookupError:
            pass

    def _watch(self, record: _WorkspaceRecord) -> None:
        try:
            code = record.process.wait(timeout=max(0.0, record.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            self._signal_group(record, signal.SIGKILL)
            code = record.process.wait()
        if record.reader is not None:
            record.reader.join(timeout=5)
        with record.lock:
            record.exit_code = code
            record.status = "stopped" if record.stop_requested else ("completed" if code == 0 else "failed")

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
        with record.lock:
            if record.status not in {"running", "stopping"} or record.process.poll() is not None:
                return self._public(record)
            record.stop_requested = True
            record.status = "stopping"
        self._signal_group(record, signal.SIGTERM)
        try:
            record.process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            self._signal_group(record, signal.SIGKILL)
            record.process.wait()
        if record.reader is not None:
            record.reader.join(timeout=5)
        if record.watcher is not None:
            record.watcher.join(timeout=5)
        with record.lock:
            record.exit_code = record.process.returncode
            record.status = "stopped"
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
            "pid": record.process.pid,
            "started_at": record.started_at_utc,
            "status": record.status,
            "exit_code": record.exit_code,
        }

    def shutdown(self) -> None:
        with self._lock:
            active = [r for r in self._records.values() if r.status in {"running", "stopping"}]
        for record in active:
            with record.lock:
                record.stop_requested = True
                record.status = "stopping"
            self._signal_group(record, signal.SIGTERM)
        for record in active:
            try:
                record.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._signal_group(record, signal.SIGKILL)
                record.process.wait()
            if record.reader is not None:
                record.reader.join(timeout=5)
            if record.watcher is not None:
                record.watcher.join(timeout=5)
