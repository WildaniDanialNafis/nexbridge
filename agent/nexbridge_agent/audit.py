from __future__ import annotations

import fcntl
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class AuditLog:
    """Owner-only, append-only JSONL audit trail for Agent command activity.

    This protects records from accidental disclosure and partial writes. It is
    not tamper-proof against the OS account that owns the Agent.
    """

    def __init__(self, path: Path):
        self.path = path.expanduser()

    @classmethod
    def default(cls) -> "AuditLog":
        configured = os.environ.get("NEXBRIDGE_AUDIT_LOG")
        path = Path(configured).expanduser() if configured else Path.home() / ".local/state/nexbridge/audit.jsonl"
        return cls(path)

    def record(self, event: str, **fields: Any) -> None:
        if not isinstance(event, str) or not event or len(event) > 64:
            raise ValueError("Invalid audit event name.")

        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent.is_symlink() or not parent.is_dir():
            raise OSError("Audit log directory must be a real directory.")
        os.chmod(parent, 0o700)

        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            **fields,
        }
        encoded = (json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.path, flags, 0o600)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError("Audit log target must be a regular file.")
            if metadata.st_uid != os.geteuid():
                raise PermissionError("Audit log must be owned by the service account.")
            # Serialize validation and append across threads and processes. Repair
            # only permissions on a file already owned by this service account.
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            if stat.S_IMODE(metadata.st_mode) & 0o077:
                os.fchmod(descriptor, 0o600)
            # Validate the complete existing journal before appending. A corrupt
            # prefix must never be made to look healthy by adding a valid record.
            with os.fdopen(os.dup(descriptor), "rb") as existing:
                for line_number, line in enumerate(existing, start=1):
                    if not line.endswith(b"\n"):
                        raise ValueError(f"Audit journal has an incomplete record at line {line_number}.")
                    try:
                        record = json.loads(line)
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise ValueError(f"Audit journal is corrupt at line {line_number}.") from exc
                    if not isinstance(record, dict) or not isinstance(record.get("event"), str):
                        raise ValueError(f"Audit journal record {line_number} has an invalid schema.")
            os.fchmod(descriptor, 0o600)
            view = memoryview(encoded)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("Could not write audit log record.")
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
