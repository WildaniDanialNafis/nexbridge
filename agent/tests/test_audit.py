import errno
import json
import os
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch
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


    def test_rejects_symlinked_parent_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            real = root / "real"
            real.mkdir()
            outside = root / "outside"
            outside.mkdir()
            (outside / "audit.jsonl").write_text("untouched", encoding="utf-8")
            link = root / "linked"
            link.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(OSError):
                AuditLog(link / "audit.jsonl").record("blocked")
            self.assertEqual((outside / "audit.jsonl").read_text(encoding="utf-8"), "untouched")

    def test_repairs_existing_log_permissions_before_append(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.jsonl"
            path.write_text("", encoding="utf-8")
            path.chmod(0o644)
            AuditLog(path).record("permission_repair")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_concurrent_records_remain_complete_json_lines(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.jsonl"
            audit = AuditLog(path)
            failures = []
            def write_records(worker):
                try:
                    for index in range(25):
                        audit.record("concurrent", worker=worker, index=index, payload="x" * 2048)
                except Exception as exc:
                    failures.append(exc)
            threads = [threading.Thread(target=write_records, args=(worker,)) for worker in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertEqual(failures, [])
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 200)
            records = [json.loads(line) for line in lines]
            self.assertEqual(len({(item["worker"], item["index"]) for item in records}), 200)

    def test_closes_descriptor_when_write_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.jsonl"
            opened = []
            original_open = os.open
            def tracked_open(*args, **kwargs):
                descriptor = original_open(*args, **kwargs)
                opened.append(descriptor)
                return descriptor
            with patch("nexbridge_agent.audit.os.open", side_effect=tracked_open), patch(
                "nexbridge_agent.audit.os.write", return_value=0
            ):
                with self.assertRaisesRegex(OSError, "Could not write"):
                    AuditLog(path).record("write_failure")
            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError):
                os.fstat(opened[0])


    def test_rejects_corrupt_existing_journal_before_append(self):
        """TEST-ID: REC-011"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.jsonl"
            path.write_text('{"event":"valid"}\\n{"event":\\n', encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaises((ValueError, OSError)):
                AuditLog(path).record("must_not_append")
            self.assertEqual(path.read_bytes(), before)

    def test_disk_full_write_failure_is_propagated_and_descriptor_closed(self):
        """TEST-ID: REC-011"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.jsonl"
            opened = []
            original_open = os.open

            def tracked_open(*args, **kwargs):
                descriptor = original_open(*args, **kwargs)
                opened.append(descriptor)
                return descriptor

            with patch("nexbridge_agent.audit.os.open", side_effect=tracked_open), patch(
                "nexbridge_agent.audit.os.write",
                side_effect=OSError(errno.ENOSPC, "No space left on device"),
            ):
                with self.assertRaises(OSError) as error:
                    AuditLog(path).record("disk_full")
            self.assertEqual(error.exception.errno, errno.ENOSPC)
            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError):
                os.fstat(opened[0])

    def test_permission_denied_audit_storage_fails_closed(self):
        """TEST-ID: REC-011"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.jsonl"
            with patch("nexbridge_agent.audit.os.open", side_effect=PermissionError("denied")):
                with self.assertRaises(PermissionError):
                    AuditLog(path).record("permission_denied")
            self.assertFalse(path.exists())

if __name__ == "__main__":
    unittest.main()
