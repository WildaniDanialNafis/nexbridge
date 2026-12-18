from __future__ import annotations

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
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.path, flags, 0o600)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError("Audit log target must be a regular file.")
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
