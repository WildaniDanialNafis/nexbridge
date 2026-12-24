import unittest

from nexbridge_agent.runtime_guard import validate_execution_target


class ExecutionTargetGuardTest(unittest.TestCase):
    def setUp(self):
        self.production_broker = {
            "broker_socket_name": "@nexbridge-owner-broker",
            "broker_uid": 991,
            "broker_projects": {"sample-app"},
        }

    def test_allows_loopback_development_relay(self):
        for url in ("ws://localhost:8787", "ws://127.0.0.1:8787", "ws://[::1]:8787"):
            with self.subTest(url=url):
                validate_execution_target(url, "development")

    def test_allows_production_wss_with_complete_broker_configuration(self):
        validate_execution_target("wss://relay.example.com", "production", **self.production_broker)

    def test_production_rejects_non_tls_and_url_userinfo(self):
        invalid = (
            "ws://relay.example.com",
            "wss://user@relay.example.com",
            "wss://user:secret@relay.example.com",
        )
        for url in invalid:
            with self.subTest(url=url), self.assertRaisesRegex(RuntimeError, "wss:// without URL userinfo"):
                validate_execution_target(url, "production", **self.production_broker)

    def test_production_requires_complete_broker_configuration(self):
        incomplete = (
            {"broker_socket_name": None, "broker_uid": 991, "broker_projects": {"sample-app"}},
            {"broker_socket_name": "@nexbridge-owner-broker", "broker_uid": None, "broker_projects": {"sample-app"}},
            {"broker_socket_name": "@nexbridge-owner-broker", "broker_uid": 991, "broker_projects": set()},
            {"broker_socket_name": "broker.sock", "broker_uid": 991, "broker_projects": {"sample-app"}},
            {"broker_socket_name": "@nexbridge-owner-broker", "broker_uid": 991, "broker_projects": {"../other"}},
        )
        for config in incomplete:
            with self.subTest(config=config), self.assertRaises(RuntimeError):
                validate_execution_target("wss://relay.example.com", "production", **config)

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

    def test_rejects_loopback_lookalikes_and_credential_urls(self):
        invalid = (
            "ws://localhost.example.com:8787",
            "ws://127.0.0.1.example.com:8787",
            "ws://localhost@evil.example:8787",
            "ws://user:pass@localhost:8787",
            "wss://localhost:8787",
            "ws://192.168.1.1:8787",
        )
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                validate_execution_target(url, "development")

    def test_rejects_non_string_inputs(self):
        for url, mode in ((None, "development"), ("ws://localhost", None), (123, "development")):
            with self.subTest(url=url, mode=mode), self.assertRaises((TypeError, ValueError)):
                validate_execution_target(url, mode)


if __name__ == "__main__":
    unittest.main()
