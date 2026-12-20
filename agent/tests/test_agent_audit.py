import json
import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.agent import ProcessManager
from nexbridge_agent.audit import AuditLog


class RejectingApprovalGate:
    async def approve(self, **_kwargs):
        return False


class AcceptingApprovalGate:
    async def approve(self, **_kwargs):
        return True


class AgentAuditIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_approval_flag_cannot_bypass_local_agent_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "Downloads"
            project = root / "sample-app"
            project.mkdir(parents=True)
            (project / "package.json").write_text('{"name":"sample-app","scripts":{}}', encoding="utf-8")
            manager = ProcessManager(root, require_local_approval=True, sandbox_required=False)
            manager.approval_gate = RejectingApprovalGate()
            try:
                await manager.handle(json.dumps({
                    "type": "run_shell_script",
                    "request_id": "approval-denied-1",
                    "project": "sample-app",
                    "script": "printf 'must-not-run\\n'",
                    "approved": True,
                }))
                self.assertEqual(manager.processes, {})
            finally:
                await manager.shutdown()

    async def test_approved_shell_execution_is_persistently_audited(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "Downloads"
            project = root / "sample-app"
            project.mkdir(parents=True)
            (project / "package.json").write_text('{"name":"sample-app","scripts":{}}', encoding="utf-8")
            audit_path = Path(temp) / "state" / "audit.jsonl"
            manager = ProcessManager(root, audit_log=AuditLog(audit_path), require_local_approval=True, sandbox_required=False, execution_mode="development")
            manager.approval_gate = AcceptingApprovalGate()
            try:
                await manager.handle(json.dumps({
                    "type": "run_shell_script",
                    "request_id": "audit-request-1",
                    "project": "sample-app",
                    "script": "printf 'audit-ok\\n'",
                    "approved": True,
                    "operator_email": "owner@example.com",
                    "operator_authentication": "cloudflare_access",
                }))
                record = next(iter(manager.processes.values()))
                await record.watcher
                events = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
                event_names = [event["event"] for event in events]
                self.assertIn("command_requested", event_names)
                self.assertIn("client_approval_flag_received", event_names)
                self.assertIn("execution_starting", event_names)
                self.assertIn("execution_started", event_names)
                self.assertIn("execution_finished", event_names)
                approval = next(event for event in events if event["event"] == "local_approval_result")
                requested = next(event for event in events if event["event"] == "command_requested")
                finished = next(event for event in events if event["event"] == "execution_finished")
                self.assertEqual(approval["operator_email"], "owner@example.com")
                self.assertEqual(requested["operator_email"], "owner@example.com")
                self.assertEqual(finished["operator_email"], "owner@example.com")
                self.assertEqual(finished["status"], "completed")
                self.assertEqual(finished["exit_code"], 0)
                self.assertNotIn("printf 'audit-ok", audit_path.read_text(encoding="utf-8"))
            finally:
                await manager.shutdown()


if __name__ == "__main__":
    unittest.main()
