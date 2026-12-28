import os
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.approval import LocalApprovalGate, OwnerBrokerApprovalGate


class FakeTTY:
    def __init__(self, response, max_write=None):
        self.response = response.encode("utf-8")
        self.max_write = max_write
        self.writes = []
        self.open_flags = None
        self.closed = []

    def open(self, path, flags):
        self.open_flags = (path, flags)
        return 42

    def write(self, fd, value):
        chunk = bytes(value[: self.max_write]) if self.max_write else bytes(value)
        self.writes.append(chunk)
        return len(chunk)

    def read(self, fd, limit):
        return self.response[:limit]

    def close(self, fd):
        self.closed.append(fd)


class LocalApprovalGateTest(unittest.IsolatedAsyncioTestCase):
    def tty_patches(self, stack, tty):
        stack.enter_context(patch("nexbridge_agent.approval.os.open", side_effect=tty.open))
        stack.enter_context(patch("nexbridge_agent.approval.os.write", side_effect=tty.write))
        stack.enter_context(patch("nexbridge_agent.approval.os.read", side_effect=tty.read))
        stack.enter_context(patch("nexbridge_agent.approval.os.close", side_effect=tty.close))
        stack.enter_context(patch("nexbridge_agent.approval.os.tcgetpgrp", return_value=123))
        stack.enter_context(patch("nexbridge_agent.approval.os.getpgrp", return_value=123))

    async def test_accepts_only_the_fresh_challenge_phrase_and_opens_tty_read_write(self):
        gate = LocalApprovalGate()
        tty = FakeTTY("APPROVE A1B2C3\n", max_write=7)
        with ExitStack() as stack:
            self.tty_patches(stack, tty)
            stack.enter_context(patch("nexbridge_agent.approval.secrets.token_hex", return_value="A1B2C3"))
            approved = await gate.approve(project="sample-app", operation="Bash script", command="printf safe")
        self.assertTrue(approved)
        self.assertEqual(tty.open_flags[0], "/dev/tty")
        self.assertTrue(tty.open_flags[1] & os.O_RDWR)
        self.assertIn(b"APPROVE A1B2C3", b"".join(tty.writes))
        self.assertEqual(tty.closed, [42])

    async def test_rejects_a_stale_or_incorrect_challenge(self):
        gate = LocalApprovalGate()
        tty = FakeTTY("APPROVE 000000\n")
        with ExitStack() as stack:
            self.tty_patches(stack, tty)
            stack.enter_context(patch("nexbridge_agent.approval.secrets.token_hex", return_value="A1B2C3"))
            approved = await gate.approve(project="sample-app", operation="Bash script", command="printf safe")
        self.assertFalse(approved)

    async def test_fails_closed_when_agent_is_backgrounded_from_terminal(self):
        gate = LocalApprovalGate()
        tty = FakeTTY("APPROVE A1B2C3\n")
        with ExitStack() as stack:
            self.tty_patches(stack, tty)
            stack.enter_context(patch("nexbridge_agent.approval.os.getpgrp", return_value=456))
            with self.assertRaisesRegex(RuntimeError, "Agent berjalan di background"):
                await gate.approve(project="sample-app", operation="Bash script", command="printf safe")
        self.assertEqual(tty.writes, [])
        self.assertEqual(tty.closed, [42])

    async def test_fails_closed_without_an_interactive_tty(self):
        gate = LocalApprovalGate()
        with patch("nexbridge_agent.approval.os.open", side_effect=OSError("no controlling terminal")):
            with self.assertRaisesRegex(RuntimeError, "terminal interaktif"):
                await gate.approve(project="sample-app", operation="Bash script", command="printf safe")

    async def test_escapes_terminal_control_and_bidi_characters(self):
        gate = LocalApprovalGate()
        tty = FakeTTY("APPROVE A1B2C3\n")
        with ExitStack() as stack:
            self.tty_patches(stack, tty)
            stack.enter_context(patch("nexbridge_agent.approval.secrets.token_hex", return_value="A1B2C3"))
            await gate.approve(project="sample-app", operation="Bash script", command="printf '\x1b[2J' \u202e")
        rendered = b"".join(tty.writes).decode("utf-8")
        self.assertIn("\\u001b", rendered)
        self.assertIn("\\u202e", rendered)
        self.assertNotIn("\x1b", rendered)

    async def test_owner_broker_approval_runs_on_calling_terminal_thread(self):
        gate = OwnerBrokerApprovalGate()
        calling_thread = threading.get_ident()
        approval_threads = []

        def approve_on_current_thread(**_kwargs):
            approval_threads.append(threading.get_ident())
            return True

        with patch.object(
            LocalApprovalGate,
            "_approve_sync",
            side_effect=approve_on_current_thread,
        ) as approve_sync:
            approved = await gate.approve(
                project="sample-app",
                operation="package_script",
                command='["/usr/bin/npm", "run", "build"]',
            )
        self.assertTrue(approved)
        self.assertEqual(approve_sync.call_count, 1)
        self.assertEqual(approve_sync.call_args.kwargs["project"], "sample-app")
        self.assertEqual(approval_threads, [calling_thread])

    def test_lan_bootstrap_uses_development_mode_without_overriding_production(self):
        root = Path(__file__).resolve().parents[2]
        setup = (root / "scripts" / "setup-lan.sh").read_text(encoding="utf-8")
        launcher = (root / "scripts" / "start-lan.sh").read_text(encoding="utf-8")
        self.assertIn("NEXBRIDGE_EXECUTION_MODE=development", setup)
        self.assertIn('if [[ "${NEXBRIDGE_EXECUTION_MODE:-development}" != "development" ]]; then', launcher)
        self.assertIn("export NEXBRIDGE_EXECUTION_MODE=development", launcher)

    def test_lan_launcher_keeps_agent_foreground_for_tty_approval(self):
        script_path = Path(__file__).resolve().parents[2] / "scripts" / "start-lan.sh"
        script = script_path.read_text(encoding="utf-8")
        self.assertIn(') 2>&1 | tee -a "$AGENT_LOG"; then', script)
        self.assertNotIn(') >"$AGENT_LOG" 2>&1 &', script)
        self.assertNotIn("AGENT_PID", script)


if __name__ == "__main__":
    unittest.main()
