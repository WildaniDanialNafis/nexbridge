import tempfile
import unittest
from pathlib import Path
from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority, OneTimeGrantRegistry, command_digest

class ApprovalProtocolTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}")
        self.now = 500.0
        self.signer = HMACGrantAuthority(b"k" * 32, "executor-boot-a", clock=lambda: self.now)
        self.verifier = HMACGrantAuthority(b"k" * 32, "executor-boot-a", clock=lambda: self.now)
        self.request = ApprovalRequest.create(request_id="signed-1", project_path=self.project,
            granted_root=self.root, operation="bash_script", argv=["/bin/bash", "-c", "id"],
            working_directory=self.project)

    def tearDown(self):
        self.temp.cleanup()

    def test_binds_argv_operation_request_id_and_working_directory(self):
        changed = ApprovalRequest.create(request_id="signed-1", project_path=self.project,
            granted_root=self.root, operation="bash_script", argv=["/bin/bash", "-c", "id; whoami"],
            working_directory=self.project)
        self.assertNotEqual(self.request.fingerprint(), changed.fingerprint())
        self.assertNotEqual(command_digest(["echo", "x"], self.project), command_digest(["echo", "x"], self.root))

    def test_signed_grant_is_verified_once(self):
        grant = self.signer.issue(self.request)
        self.assertTrue(self.verifier.consume(grant, self.request))
        self.assertFalse(self.verifier.consume(grant, self.request))

    def test_rejects_mismatch_without_burning_valid_nonce(self):
        grant = self.signer.issue(self.request)
        changed = ApprovalRequest.create(request_id="signed-1", project_path=self.project,
            granted_root=self.root, operation="bash_script", argv=["/bin/bash", "-c", "id; whoami"],
            working_directory=self.project)
        self.assertFalse(self.verifier.consume(grant, changed))
        self.assertTrue(self.verifier.consume(grant, self.request))

    def test_rejects_tampering_wrong_executor_and_expiry(self):
        grant = self.signer.issue(self.request, ttl_seconds=2)
        wrong = HMACGrantAuthority(b"k" * 32, "executor-boot-b", clock=lambda: self.now)
        self.assertFalse(wrong.consume(grant, self.request))
        tampered = type(grant)(grant.token[:-1] + ("A" if grant.token[-1] != "A" else "B"))
        self.assertFalse(self.verifier.consume(tampered, self.request))
        self.now += 2
        self.assertFalse(self.verifier.consume(grant, self.request))

    def test_rejects_short_key_and_invalid_ttl(self):
        with self.assertRaises(ValueError):
            HMACGrantAuthority(b"short", "executor")
        with self.assertRaises(ValueError):
            self.signer.issue(self.request, ttl_seconds=31)
        with self.assertRaises(ValueError):
            command_digest(["x" * 16000] * 4, self.project)

if __name__ == "__main__":
    unittest.main()
