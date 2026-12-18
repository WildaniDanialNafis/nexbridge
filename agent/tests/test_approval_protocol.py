import tempfile
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import (
    ApprovalRequest,
    Ed25519GrantAuthority,
    HMACGrantAuthority,
    OneTimeGrantRegistry,
    canonical_project_path,
    command_digest,
)


class Ed25519GrantAuthorityTest(unittest.TestCase):
    def test_private_signer_and_public_verifier_are_separate_and_one_time(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "sample-app"
            project.mkdir()
            (project / "package.json").write_text('{"scripts":{"build":"next build"}}', encoding="utf-8")
            request = ApprovalRequest.create(
                request_id="ed25519-request-1",
                project_path=project,
                granted_root=root,
                operation="package_script",
                argv=["/usr/bin/npm", "run", "build"],
                working_directory=project,
            )
            private_key = Ed25519PrivateKey.generate()
            signer = Ed25519GrantAuthority(
                executor_instance_id="executor-instance-a",
                private_key=private_key,
                public_key=private_key.public_key(),
                clock=lambda: 1000.0,
            )
            verifier = Ed25519GrantAuthority(
                executor_instance_id="executor-instance-a",
                public_key=private_key.public_key(),
                clock=lambda: 1000.0,
            )
            grant = signer.issue(request)
            self.assertTrue(verifier.consume(grant, request))
            self.assertFalse(verifier.consume(grant, request))
            with self.assertRaises(RuntimeError):
                verifier.issue(request)

            wrong_key = Ed25519PrivateKey.generate().public_key()
            wrong_verifier = Ed25519GrantAuthority(
                executor_instance_id="executor-instance-a",
                public_key=wrong_key,
                clock=lambda: 1000.0,
            )
            self.assertFalse(wrong_verifier.consume(signer.issue(request), request))

    def test_executor_instance_binding_rejects_grant_from_previous_process(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "sample-app"
            project.mkdir()
            (project / "package.json").write_text('{"scripts":{"build":"next build"}}', encoding="utf-8")
            request = ApprovalRequest.create(
                request_id="ed25519-request-2",
                project_path=project,
                granted_root=root,
                operation="package_script",
                argv=["/usr/bin/npm", "run", "build"],
                working_directory=project,
            )
            private_key = Ed25519PrivateKey.generate()
            signer = Ed25519GrantAuthority(
                executor_instance_id="executor-instance-old",
                private_key=private_key,
                public_key=private_key.public_key(),
                clock=lambda: 1000.0,
            )
            new_executor = Ed25519GrantAuthority(
                executor_instance_id="executor-instance-new",
                public_key=private_key.public_key(),
                clock=lambda: 1000.0,
            )
            self.assertFalse(new_executor.consume(signer.issue(request), request))


class ApprovalRequestTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "grants"
        self.root.mkdir()
        self.project = self.root / "sample-app"
        self.project.mkdir()
        (self.project / "package.json").write_text('{"scripts":{"test":"vitest"}}')
        self.argv = ["/usr/bin/npm", "run", "test"]

    def tearDown(self):
        self.temp.cleanup()

    def make_request(self, **overrides):
        values = {
            "request_id": "request-123",
            "project_path": self.project,
            "granted_root": self.root,
            "operation": "package_script",
            "argv": self.argv,
            "working_directory": self.project,
        }
        values.update(overrides)
        return ApprovalRequest.create(**values)

    def test_binds_request_to_project_operation_and_exact_argv(self):
        request = self.make_request()
        changed_argv = self.make_request(argv=["/usr/bin/npm", "run", "build"])
        changed_operation = self.make_request(operation="command_console")
        changed_id = self.make_request(request_id="request-456")
        self.assertEqual(len(request.command_sha256), 64)
        self.assertNotEqual(request.fingerprint(), changed_argv.fingerprint())
        self.assertNotEqual(request.fingerprint(), changed_operation.fingerprint())
        self.assertNotEqual(request.fingerprint(), changed_id.fingerprint())

    def test_package_script_fingerprint_binds_package_manifest_bytes(self):
        first = self.make_request()
        manifest = self.project / "package.json"
        manifest.write_text('{"scripts":{"test":"vitest --run"}}')
        changed = self.make_request()
        self.assertNotEqual(first.fingerprint(), changed.fingerprint())

    def test_digest_can_bind_the_exact_manifest_bytes_displayed_to_owner(self):
        manifest_bytes = (self.project / "package.json").read_bytes()
        file_digest = command_digest(self.argv, self.project, operation="package_script")
        displayed_bytes_digest = command_digest(
            self.argv,
            self.project,
            operation="package_script",
            _package_manifest_bytes=manifest_bytes,
        )
        changed_bytes_digest = command_digest(
            self.argv,
            self.project,
            operation="package_script",
            _package_manifest_bytes=b'{"scripts":{"test":"different"}}',
        )
        self.assertEqual(file_digest, displayed_bytes_digest)
        self.assertNotEqual(file_digest, changed_bytes_digest)

    def test_rejects_symlinked_or_oversized_package_manifest(self):
        manifest = self.project / "package.json"
        manifest.unlink()
        outside = self.root / "outside.json"
        outside.write_text("{}")
        manifest.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.make_request()
        manifest.unlink()
        manifest.write_text("x" * 1_048_577)
        with self.assertRaisesRegex(ValueError, "batas ukuran"):
            self.make_request()

    def test_digest_binds_working_directory(self):
        other = self.root / "other"
        other.mkdir()
        first = command_digest(self.argv, self.project, operation="command_console")
        second = command_digest(self.argv, other, operation="command_console")
        self.assertNotEqual(first, second)

    def test_git_operation_labels_require_exact_git_argument_shapes(self):
        valid = self.make_request(
            operation="git_push",
            argv=["/usr/bin/git", "push", "origin", "main"],
        )
        self.assertEqual(valid.operation, "git_push")
        invalid_commands = (
            ("git_push", ["/usr/bin/python3", "-c", "print('not git')"]),
            ("git_fetch", ["/usr/bin/git", "push"]),
            ("git_push", ["/usr/bin/git", "push"]),
            ("git_pull", ["/usr/bin/git", "pull", "--ff-only"]),
            ("git_checkout", ["/usr/bin/git", "switch", "../outside"]),
            ("git_push", ["/usr/bin/git", "push", "origin", "--force"]),
            ("git_pull", ["/usr/bin/git", "pull", "--ff-only", "origin", "--rebase"]),
            ("git_commit", ["/usr/bin/git", "commit", "-m", "bad\\nmessage"]),
        )
        for operation, argv in invalid_commands:
            with self.subTest(operation=operation, argv=argv), self.assertRaisesRegex(ValueError, "Argumen Git|executable Git"):
                self.make_request(operation=operation, argv=argv)

    def test_rejects_unknown_operation_and_invalid_request_id(self):
        with self.assertRaisesRegex(ValueError, "allowlist"):
            self.make_request(operation="arbitrary_command")
        with self.assertRaisesRegex(ValueError, "Request ID"):
            self.make_request(request_id="../replay")

    def test_rejects_project_outside_grant_root(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "package.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "langsung di bawah"):
            self.make_request(project_path=outside)

    def test_rejects_symlink_project(self):
        alias = self.root / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.make_request(project_path=alias)

    def test_rejects_working_directory_other_than_project_root(self):
        with self.assertRaisesRegex(ValueError, "tepat di root proyek"):
            self.make_request(working_directory=self.root)

    def test_rejects_shell_nul_and_oversized_argv(self):
        for argv in ([], ["echo", "bad\x00arg"], ["x" * 16001], ["echo"] * 257):
            with self.subTest(argv_length=len(argv)), self.assertRaises(ValueError):
                command_digest(argv, self.project, operation="command_console")


class OneTimeGrantRegistryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}")
        self.now = 100.0
        self.registry = OneTimeGrantRegistry(clock=lambda: self.now)
        self.request = ApprovalRequest.create(
            request_id="grant-1",
            project_path=self.project,
            granted_root=self.root,
            operation="bash_script",
            argv=["/bin/bash", "-c", "printf safe"],
            working_directory=self.project,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_grant_is_bound_to_exact_request_and_consumed_once(self):
        handle = self.registry.issue(self.request)
        self.assertFalse(self.registry.consume(handle, ApprovalRequest(
            request_id="grant-1",
            project_path=str(self.project),
            operation="bash_script",
            command_sha256="0" * 64,
            project_snapshot_sha256="0" * 64,
        )))
        self.assertFalse(self.registry.consume(handle, self.request))

    def test_grant_can_be_consumed_once_for_matching_request(self):
        handle = self.registry.issue(self.request)
        self.assertTrue(self.registry.consume(handle, self.request))
        self.assertFalse(self.registry.consume(handle, self.request))

    def test_expired_grant_is_rejected_and_removed(self):
        handle = self.registry.issue(self.request, ttl_seconds=2)
        self.now += 2
        self.assertFalse(self.registry.consume(handle, self.request))
        self.assertFalse(self.registry.consume(handle, self.request))

    def test_ttl_is_bounded(self):
        for ttl in (0, -1, 30.01):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.registry.issue(self.request, ttl_seconds=ttl)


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

    def test_rejects_noncanonical_base64url_aliases(self):
        import base64
        import string

        grant = self.signer.issue(self.request)
        payload_segment, signature_segment = grant.token.split(".")
        alphabet = string.ascii_letters + string.digits + "-_"

        def alias(segment):
            decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
            for char in alphabet:
                candidate = segment[:-1] + char
                if candidate == segment:
                    continue
                candidate_decoded = base64.urlsafe_b64decode(
                    candidate + "=" * (-len(candidate) % 4)
                )
                if candidate_decoded == decoded:
                    return candidate
            self.fail("Expected a non-canonical base64url alias.")

        payload_alias = alias(payload_segment)
        signature_alias = alias(signature_segment)
        grant_type = type(grant)
        self.assertFalse(self.verifier.consume(
            grant_type(payload_alias + "." + signature_segment), self.request
        ))
        self.assertFalse(self.verifier.consume(
            grant_type(payload_segment + "." + signature_alias), self.request
        ))

    def test_rejects_malformed_token_segments(self):
        for token in ("!", "a.b.c", "%%%." + "A" * 43, "A." + "!" * 43):
            with self.subTest(token=token):
                self.assertFalse(self.verifier.consume(type(self.signer.issue(self.request))(token), self.request))

    def test_rejects_short_key_and_invalid_ttl(self):
        with self.assertRaises(ValueError):
            HMACGrantAuthority(b"short", "executor")
        with self.assertRaises(ValueError):
            self.signer.issue(self.request, ttl_seconds=31)
        with self.assertRaises(ValueError):
            self.signer.issue(self.request, ttl_seconds=float("nan"))
        with self.assertRaises(ValueError):
            self.signer.issue(self.request, ttl_seconds=True)
        with self.assertRaises(ValueError):
            command_digest(["x" * 16000] * 4, self.project)


if __name__ == "__main__":
    unittest.main()
