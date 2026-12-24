from __future__ import annotations

import re
from urllib.parse import urlsplit


_SOCKET_NAME = re.compile(r"^@nexbridge-[A-Za-z0-9_.-]{1,90}$")
_PROJECT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def validate_execution_target(
    websocket_url: str,
    execution_mode: str,
    *,
    broker_socket_name: str | None = None,
    broker_uid: int | None = None,
    broker_projects: set[str] | frozenset[str] | None = None,
) -> None:
    """Validate relay transport and the execution boundary for the selected mode.

    Production is accepted only when the relay uses authenticated TLS transport
    and the Agent has an explicit Owner Broker socket, UID, and project allowlist.
    Direct subprocess execution remains independently disabled by ProcessManager.
    """
    if not isinstance(websocket_url, str) or not isinstance(execution_mode, str):
        raise ValueError("WebSocket URL and execution mode must be strings.")

    if execution_mode not in {"development", "production"}:
        raise ValueError("NEXBRIDGE_EXECUTION_MODE must be 'development' or 'production'.")

    parsed = urlsplit(websocket_url)
    if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
        raise ValueError("NEXBRIDGE_WS_URL must be a valid ws:// or wss:// URL.")

    if execution_mode == "production":
        if parsed.scheme != "wss" or parsed.username is not None or parsed.password is not None:
            raise RuntimeError("Production Agent requires wss:// without URL userinfo.")
        if not isinstance(broker_socket_name, str) or not _SOCKET_NAME.fullmatch(broker_socket_name):
            raise RuntimeError("Production Agent requires a valid NEXBRIDGE_BROKER_SOCKET.")
        if type(broker_uid) is not int or broker_uid < 0:
            raise RuntimeError("Production Agent requires a valid NEXBRIDGE_BROKER_UID.")
        if (
            not isinstance(broker_projects, (set, frozenset))
            or not broker_projects
            or any(
                not isinstance(name, str)
                or not _PROJECT_NAME.fullmatch(name)
                or name in {".", ".."}
                for name in broker_projects
            )
        ):
            raise RuntimeError(
                "Production Agent requires a non-empty, valid NEXBRIDGE_BROKER_PROJECTS allowlist."
            )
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
