import unittest

from nexbridge_agent.runtime_guard import validate_execution_target


class ExecutionTargetGuardTest(unittest.TestCase):
    def test_allows_loopback_development_relay(self):
        for url in ("ws://localhost:8787", "ws://127.0.0.1:8787", "ws://[::1]:8787"):
            with self.subTest(url=url):
                validate_execution_target(url, "development")

    def test_production_requires_explicit_broker_configuration(self):
        with self.assertRaisesRegex(RuntimeError, "explicit Broker"):
            validate_execution_target("wss://relay.example.com", "production")

    def test_allows_tls_production_relay_only_with_broker_configuration(self):
        validate_execution_target(
            "wss://relay.example.com",
            "production",
            broker_configured=True,
        )

    def test_production_rejects_non_tls_or_credentialed_relay(self):
        for url in ("ws://relay.example.com", "wss://user:secret@relay.example.com"):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                validate_execution_target(url, "production", broker_configured=True)

    def test_blocks_remote_relay_in_development_mode(self):
        for url in ("wss://relay.example.com", "ws://192.168.1.10:8787"):
            with self.subTest(url=url), self.assertRaisesRegex(RuntimeError, "loopback-only"):
                validate_execution_target(url, "development")

    def test_rejects_unknown_mode(self):
        with self.assertRaisesRegex(ValueError, "NEXBRIDGE_EXECUTION_MODE"):
            validate_execution_target("ws://localhost:8787", "bypass")

    def test_rejects_invalid_url(self):
        for url in ("", "https://relay.example.com", "ws:///missing-host"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_execution_target(url, "development")


if __name__ == "__main__":
    unittest.main()
