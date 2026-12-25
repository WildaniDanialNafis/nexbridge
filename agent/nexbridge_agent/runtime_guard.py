from __future__ import annotations

import re
from urllib.parse import urlsplit

_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
_BROKER_SOCKET = re.compile(r"^@nexbridge-[A-Za-z0-9_.-]{1,90}$")


def validate_execution_target(
    websocket_url: str,
    execution_mode: str,
    *,
    broker_socket_name: str | None = None,
    broker_uid: int | None = None,
    broker_projects: set[str] | None = None,
    agent_uid: int | None = None,
    executor_uid: int | None = None,
    approval_gid: int | None = None,
    staging_relay_host: str | None = None,
) -> None:
    """Enforce loopback-only development and Broker-only staging/production with a staging host allowlist."""
    if not isinstance(websocket_url, str) or not isinstance(execution_mode, str):
        raise ValueError("WebSocket URL and execution mode must be strings.")
    if execution_mode not in {"development", "staging", "production"}:
        raise ValueError("NEXBRIDGE_EXECUTION_MODE must be 'development', 'staging', or 'production'.")
    try:
        parsed = urlsplit(websocket_url)
        hostname = parsed.hostname
        parsed.port
    except ValueError as exc:
        raise ValueError("NEXBRIDGE_WS_URL must be a valid WebSocket URL.") from exc
    if parsed.scheme not in {"ws", "wss"} or not hostname:
        raise ValueError("NEXBRIDGE_WS_URL must be a valid ws:// or wss:// URL.")
    if parsed.username is not None or parsed.password is not None:
        raise RuntimeError("NEXBRIDGE_WS_URL must not contain userinfo credentials.")

    if execution_mode == "staging":
        if (
            parsed.scheme != "wss"
            or not isinstance(staging_relay_host, str)
            or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", staging_relay_host.lower())
            or hostname != staging_relay_host.lower()
            or parsed.port not in (None, 443)
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError(
                "Staging Agent requires credential-free wss:// to the exact "
                "NEXBRIDGE_STAGING_RELAY_HOST, on port 443, without URL path, query, or fragment."
            )
        if (
            not isinstance(broker_socket_name, str)
            or not _BROKER_SOCKET.fullmatch(broker_socket_name)
            or type(broker_uid) is not int or broker_uid <= 0
            or not isinstance(broker_projects, set) or not broker_projects
            or any(
                not isinstance(name, str) or not _PROJECT_NAME.fullmatch(name)
                or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name
                for name in broker_projects
            )
            or type(agent_uid) is not int or agent_uid <= 0
            or type(executor_uid) is not int or executor_uid <= 0
            or len({agent_uid, broker_uid, executor_uid}) != 3
            or type(approval_gid) is not int or approval_gid <= 0
        ):
            raise RuntimeError(
                "Staging Agent requires the same complete Broker socket, Broker UID, "
                "non-empty project allowlist, distinct service UIDs, and approval GID as production."
            )
        return

    if execution_mode == "production":
        if parsed.scheme != "wss":
            raise RuntimeError("Production Agent requires a credential-free wss:// relay URL.")
        if (
            not isinstance(broker_socket_name, str)
            or not _BROKER_SOCKET.fullmatch(broker_socket_name)
            or type(broker_uid) is not int or broker_uid <= 0
            or not isinstance(broker_projects, set) or not broker_projects
            or any(
                not isinstance(name, str) or not _PROJECT_NAME.fullmatch(name)
                or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name
                for name in broker_projects
            )
            or type(agent_uid) is not int or agent_uid <= 0
            or type(executor_uid) is not int or executor_uid <= 0
            or len({agent_uid, broker_uid, executor_uid}) != 3
            or type(approval_gid) is not int or approval_gid <= 0
        ):
            raise RuntimeError(
                "Production Agent requires a complete Broker socket, Broker UID, "
                "non-empty project allowlist, distinct service UIDs, and approval GID."
            )
        return

    if parsed.scheme != "ws" or hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(
            "Development execution is loopback-only. Use ws://localhost or "
            "ws://127.0.0.1; remote WebSocket targets are blocked."
        )
