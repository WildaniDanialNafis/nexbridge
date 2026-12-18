import io
import unittest
from pathlib import Path
from unittest.mock import patch

from nexbridge_agent.approval import LocalApprovalGate


class LocalApprovalGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_only_the_fresh_challenge_phrase(self):
        gate = LocalApprovalGate()
        with patch("nexbridge_agent.approval.secrets.token_hex", return_value="A1B2C3"), patch.object(
            Path, "open", return_value=io.StringIO("APPROVE A1B2C3\n")
        ):
            approved = await gate.approve(project="sample-app", operation="Bash script", command="printf safe")
        self.assertTrue(approved)

    async def test_rejects_a_stale_or_incorrect_challenge(self):
        gate = LocalApprovalGate()
        with patch("nexbridge_agent.approval.secrets.token_hex", return_value="A1B2C3"), patch.object(
            Path, "open", return_value=io.StringIO("APPROVE 000000\n")
        ):
            approved = await gate.approve(project="sample-app", operation="Bash script", command="printf safe")
        self.assertFalse(approved)

    async def test_fails_closed_without_an_interactive_tty(self):
        gate = LocalApprovalGate()
        with patch.object(Path, "open", side_effect=OSError("no controlling terminal")):
            with self.assertRaisesRegex(RuntimeError, "terminal interaktif"):
                await gate.approve(project="sample-app", operation="Bash script", command="printf safe")


if __name__ == "__main__":
    unittest.main()
