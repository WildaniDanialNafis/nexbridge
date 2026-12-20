from __future__ import annotations

from urllib.parse import urlsplit


def validate_execution_target(websocket_url: str, execution_mode: str) -> None:
    """Fail closed until remote commands use the isolated broker/executor path.

    The current ProcessManager still launches subprocesses under the Agent UID.
    This guard intentionally makes that implementation usable only against a
    loopback development relay. There is no environment-variable bypass for
    remote production execution.
    """
    if not isinstance(websocket_url, str) or not isinstance(execution_mode, str):
        raise ValueError("WebSocket URL and execution mode must be strings.")

    if execution_mode not in {"development", "production"}:
        raise ValueError("NEXBRIDGE_EXECUTION_MODE must be 'development' or 'production'.")

    parsed = urlsplit(websocket_url)
    if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
        raise ValueError("NEXBRIDGE_WS_URL must be a valid ws:// or wss:// URL.")

    if execution_mode == "production":
        raise RuntimeError(
            "Production execution is blocked: Agent ProcessManager is not yet "
            "integrated with the isolated Broker/Executor and dedicated OS identities. "
            "Use the loopback-only development mode until host isolation acceptance "
            "tests pass. Do not expose this Agent to a remote relay."
        )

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
