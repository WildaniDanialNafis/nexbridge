import unittest
from pathlib import Path

from nexbridge_agent.agent import ProcessManager
from nexbridge_agent.runtime_guard import validate_execution_target


class ExecutionTargetGuardTest(unittest.TestCase):
    def setUp(self):
        self.broker_config = {
            "broker_socket_name": "@nexbridge-owner-broker-test",
            "broker_uid": 2002,
            "broker_projects": {"demo", "sample-app"},
            "agent_uid": 2001,
            "executor_uid": 2003,
            "approval_gid": 2004,
        }

    def test_allows_loopback_development_relay_without_broker_configuration(self):
        for url in ("ws://localhost:8787", "ws://127.0.0.1:8787", "ws://[::1]:8787"):
            with self.subTest(url=url):
                validate_execution_target(url, "development")

    def test_allows_production_only_for_credential_free_wss_and_complete_broker_config(self):
        validate_execution_target("wss://relay.example.com", "production", **self.broker_config)

    def test_production_requires_complete_broker_and_service_identity_configuration(self):
        for missing in ("broker_socket_name", "broker_uid", "broker_projects", "agent_uid", "executor_uid", "approval_gid"):
            config = dict(self.broker_config)
            config[missing] = None
            with self.subTest(missing=missing), self.assertRaisesRegex(RuntimeError, "complete Broker"):
                validate_execution_target("wss://relay.example.com", "production", **config)
        config = dict(self.broker_config)
        config["broker_projects"] = set()
        with self.assertRaisesRegex(RuntimeError, "complete Broker"):
            validate_execution_target("wss://relay.example.com", "production", **config)

    def test_production_rejects_non_wss_and_userinfo_urls(self):
        for url in ("ws://relay.example.com", "ws://localhost:8787",
                    "wss://user:secret@relay.example.com", "wss://@relay.example.com"):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                validate_execution_target(url, "production", **self.broker_config)

    def test_staging_requires_exact_allowlisted_wss_relay_host(self):
        validate_execution_target(
            "wss://relay-staging.example.com", "staging",
            staging_relay_host="relay-staging.example.com", **self.broker_config,
        )
        validate_execution_target(
            "wss://relay-staging.example.com:443/", "staging",
            staging_relay_host="relay-staging.example.com", **self.broker_config,
        )
        with self.assertRaisesRegex(RuntimeError, "Staging Agent requires the same complete Broker"):
            validate_execution_target(
                "wss://relay-staging.example.com", "staging",
                staging_relay_host="relay-staging.example.com",
            )
        for url, host in (
            ("ws://relay-staging.example.com", "relay-staging.example.com"),
            ("wss://other.example.com", "relay-staging.example.com"),
            ("wss://relay-staging.example.com.evil.test", "relay-staging.example.com"),
            ("wss://user:secret@relay-staging.example.com", "relay-staging.example.com"),
            ("wss://relay-staging.example.com:8443", "relay-staging.example.com"),
            ("wss://relay-staging.example.com/path", "relay-staging.example.com"),
            ("wss://relay-staging.example.com?role=agent", "relay-staging.example.com"),
        ):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                validate_execution_target(
                    url, "staging", staging_relay_host=host, **self.broker_config,
                )
        with self.assertRaisesRegex(RuntimeError, "NEXBRIDGE_STAGING_RELAY_HOST"):
            validate_execution_target(
                "wss://relay-staging.example.com", "staging",
                staging_relay_host="relay-staging.example.com",
            )

    def test_staging_process_manager_rejects_direct_agent_execution(self):
        manager = ProcessManager(
            Path("/tmp"), execution_mode="staging",
            broker_socket_name=self.broker_config["broker_socket_name"],
            broker_uid=self.broker_config["broker_uid"],
            broker_projects=self.broker_config["broker_projects"],
        )
        with self.assertRaisesRegex(RuntimeError, "Direct Agent subprocess execution is disabled"):
            manager._assert_direct_execution_allowed()

    def test_development_remains_loopback_only(self):
        for url in ("wss://relay.example.com", "ws://192.168.1.10:8787",
                    "ws://localhost.example.com:8787", "ws://user:secret@localhost:8787"):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                validate_execution_target(url, "development")

    def test_rejects_unknown_mode_and_invalid_url(self):
        with self.assertRaisesRegex(ValueError, "NEXBRIDGE_EXECUTION_MODE"):
            validate_execution_target("ws://localhost:8787", "bypass")
        for url in ("", "https://relay.example.com", "ws:///missing-host", "wss://relay.example.com:bad"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_execution_target(url, "development")

    def test_rejects_colliding_service_uids_and_invalid_allowlist(self):
        config = dict(self.broker_config)
        config["executor_uid"] = config["agent_uid"]
        with self.assertRaisesRegex(RuntimeError, "complete Broker"):
            validate_execution_target("wss://relay.example.com", "production", **config)
        config = dict(self.broker_config)
        config["broker_projects"] = {"..", "demo"}
        with self.assertRaisesRegex(RuntimeError, "complete Broker"):
            validate_execution_target("wss://relay.example.com", "production", **config)


if __name__ == "__main__":
    unittest.main()
