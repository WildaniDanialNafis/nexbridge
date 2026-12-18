from __future__ import annotations

from urllib.parse import urlsplit


def validate_execution_target(
    websocket_url: str,
    execution_mode: str,
    *,
    broker_configured: bool = False,
) -> None:
    """Permit remote production relay access only when Broker routing is configured.

    Production commands must use the Broker/Executor path. Direct Agent
    subprocess helpers remain blocked by ProcessManager._assert_direct_execution_allowed.
    """
    if execution_mode not in {"development", "production"}:
        raise ValueError("NEXBRIDGE_EXECUTION_MODE must be 'development' or 'production'.")

    parsed = urlsplit(websocket_url)
    if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
        raise ValueError("NEXBRIDGE_WS_URL must be a valid ws:// or wss:// URL.")

    if execution_mode == "production":
        if not broker_configured:
            raise RuntimeError(
                "Production relay access requires an explicit Broker socket, Broker UID, "
                "and project allowlist. Direct Agent subprocess execution is disabled."
            )
        if parsed.scheme != "wss" or parsed.username is not None or parsed.password is not None:
            raise RuntimeError("Production relay access requires a credential-free wss:// URL.")
        return

    if (
        parsed.scheme != "ws"
        or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise RuntimeError(
            "Development execution is loopback-only. Use ws://localhost or "
            "ws://127.0.0.1; remote WebSocket targets are blocked."
        )
