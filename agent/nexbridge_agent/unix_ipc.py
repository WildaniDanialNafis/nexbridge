from __future__ import annotations

import json
import re
import socket
import struct
from pathlib import Path
from dataclasses import dataclass
from typing import Any

_MAX_FRAME_BYTES = 64 * 1024
_PEERCRED_STRUCT = struct.Struct("3i")
_FRAME_LENGTH = struct.Struct("!I")
_ABSTRACT_SOCKET = re.compile(r"^@nexbridge-[A-Za-z0-9_.-]{1,90}$")
_FILESYSTEM_SOCKETS = {
    "/run/nexbridge-broker/agent.sock",
    "/run/nexbridge-executor/executor.sock",
}


def unix_socket_address(name: str | Path) -> str:
    """Resolve only the two protected production paths or test abstract names."""
    value = str(name)
    if _ABSTRACT_SOCKET.fullmatch(value):
        return "\\0" + value[1:]
    if value not in _FILESYSTEM_SOCKETS:
        raise ValueError("NexBridge IPC socket path is not an approved protected endpoint.")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("NexBridge IPC socket path must be absolute and traversal-free.")
    for parent in path.parents:
        if parent == Path("/"):
            continue
        if parent.is_symlink():
            raise PermissionError("NexBridge IPC socket path contains a symlinked parent.")
    return value


@dataclass(frozen=True, slots=True)
class PeerCredentials:
    pid: int
    uid: int
    gid: int


def peer_credentials(connection: socket.socket) -> PeerCredentials:
    """Read kernel-authenticated AF_UNIX peer credentials (Linux SO_PEERCRED)."""
    if not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("SO_PEERCRED hanya tersedia pada Linux.")
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEERCRED_STRUCT.size)
    if len(raw) != _PEERCRED_STRUCT.size:
        raise RuntimeError("Kernel mengembalikan peer credentials yang tidak valid.")
    pid, uid, gid = _PEERCRED_STRUCT.unpack(raw)
    if pid <= 0 or uid < 0 or gid < 0:
        raise RuntimeError("Peer credentials tidak valid.")
    return PeerCredentials(pid=pid, uid=uid, gid=gid)


def require_peer_uid(connection: socket.socket, expected_uid: int) -> PeerCredentials:
    if type(expected_uid) is not int or expected_uid < 0:
        raise ValueError("UID yang diizinkan tidak valid.")
    peer = peer_credentials(connection)
    if peer.uid != expected_uid:
        raise PermissionError("UID peer Unix socket tidak diizinkan.")
    return peer


def _recv_exact(connection: socket.socket, length: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < length:
        chunk = connection.recv(length - len(chunks))
        if not chunk:
            raise ConnectionError("Unix socket ditutup sebelum frame lengkap.")
        chunks.extend(chunk)
    return bytes(chunks)


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Frame IPC memiliki key JSON duplikat.")
        result[key] = value
    return result


def _reject_non_finite(value: str) -> None:
    raise ValueError(f"Nilai numerik JSON tidak valid: {value}")


def receive_json(
    connection: socket.socket,
    *,
    max_bytes: int = _MAX_FRAME_BYTES,
) -> dict[str, Any]:
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_FRAME_BYTES:
        raise ValueError("Batas frame tidak valid.")
    (length,) = _FRAME_LENGTH.unpack(_recv_exact(connection, _FRAME_LENGTH.size))
    if length == 0 or length > max_bytes:
        raise ValueError("Ukuran frame Unix socket tidak diizinkan.")
    payload = _recv_exact(connection, length)
    value = json.loads(
        payload.decode("utf-8"),
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_non_finite,
    )
    if not isinstance(value, dict):
        raise ValueError("Frame IPC harus berupa objek JSON.")
    return value


def send_json(
    connection: socket.socket,
    value: dict[str, Any],
    *,
    max_bytes: int = _MAX_FRAME_BYTES,
) -> None:
    if (
        not isinstance(value, dict)
        or type(max_bytes) is not int
        or not 1 <= max_bytes <= _MAX_FRAME_BYTES
    ):
        raise ValueError("Frame IPC tidak valid.")
    payload = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if not payload or len(payload) > max_bytes:
        raise ValueError("Ukuran frame Unix socket melebihi batas.")
    connection.sendall(_FRAME_LENGTH.pack(len(payload)) + payload)
