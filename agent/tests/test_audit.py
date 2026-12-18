import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.audit import AuditLog


class AuditLogTest(unittest.TestCase):
    def test_appends_jsonl_records_with_private_permissions(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state" / "nexbridge" / "audit.jsonl"
            audit = AuditLog(path)
            audit.record("command_requested", request_id="req-1", operation="run_shell_script")
            audit.record("execution_finished", process_id="proc-1", status="completed", exit_code=0)

            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([item["event"] for item in records], ["command_requested", "execution_finished"])
            self.assertEqual(records[0]["request_id"], "req-1")
            self.assertTrue(records[0]["timestamp"])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_refuses_symlink_log_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "target.txt"
            target.write_text("do not overwrite", encoding="utf-8")
            link = root / "audit.jsonl"
            link.symlink_to(target)
            with self.assertRaises(OSError):
                AuditLog(link).record("command_requested")
            self.assertEqual(target.read_text(encoding="utf-8"), "do not overwrite")

    def test_rejects_invalid_event_name(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                AuditLog(Path(temp) / "audit.jsonl").record("")


if __name__ == "__main__":
    unittest.main()
