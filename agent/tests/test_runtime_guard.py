import unittest

from nexbridge_agent.runtime_guard import validate_execution_target


class ExecutionTargetGuardTest(unittest.TestCase):
    def test_allows_loopback_development_relay(self):
        for url in ("ws://localhost:8787", "ws://127.0.0.1:8787", "ws://[::1]:8787"):
            with self.subTest(url=url):
                validate_execution_target(url, "development")

    def test_blocks_production_even_when_relay_uses_tls(self):
        with self.assertRaisesRegex(RuntimeError, "Production execution is blocked"):
            validate_execution_target("wss://relay.example.com", "production")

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
