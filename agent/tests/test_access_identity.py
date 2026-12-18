import unittest

from nexbridge_agent.agent import build_relay_headers


class RelayAccessHeaderTest(unittest.TestCase):
    def test_local_mode_uses_only_agent_bearer_header(self):
        self.assertEqual(
            build_relay_headers("agent-secret"),
            {"Authorization": "Bearer agent-secret"},
        )

    def test_access_mode_adds_service_token_headers(self):
        self.assertEqual(
            build_relay_headers(
                "agent-secret",
                "client-id",
                "client-secret",
                access_required=True,
            ),
            {
                "Authorization": "Bearer agent-secret",
                "CF-Access-Client-Id": "client-id",
                "CF-Access-Client-Secret": "client-secret",
            },
        )

    def test_rejects_partial_service_token_configuration(self):
        with self.assertRaisesRegex(ValueError, "diisi berpasangan"):
            build_relay_headers("agent-secret", access_client_id="client-id")

    def test_requires_service_token_when_access_mode_is_enabled(self):
        with self.assertRaisesRegex(ValueError, "Cloudflare Access diwajibkan"):
            build_relay_headers("agent-secret", access_required=True)

    def test_requires_agent_bearer_token(self):
        with self.assertRaisesRegex(ValueError, "AGENT_TOKEN"):
            build_relay_headers("")


if __name__ == "__main__":
    unittest.main()
