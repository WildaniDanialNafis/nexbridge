from __future__ import annotations

import array
import json
import os
import socket
import struct
from dataclasses import dataclass
from typing import Any

_MAX_FRAME_BYTES = 64 * 1024
_PEERCRED_STRUCT = struct.Struct("3i")
_FRAME_LENGTH = struct.Struct("!I")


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


def _decode_json(payload: bytes) -> dict[str, Any]:
    value = json.loads(
        payload.decode("utf-8"),
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_non_finite,
    )
    if not isinstance(value, dict):
        raise ValueError("Frame IPC harus berupa objek JSON.")
    return value


def _encode_json(value: dict[str, Any], max_bytes: int) -> bytes:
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
    return _FRAME_LENGTH.pack(len(payload)) + payload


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
    return _decode_json(_recv_exact(connection, length))


def send_json(
    connection: socket.socket,
    value: dict[str, Any],
    *,
    max_bytes: int = _MAX_FRAME_BYTES,
) -> None:
    connection.sendall(_encode_json(value, max_bytes))


def send_json_with_fd(
    connection: socket.socket,
    value: dict[str, Any],
    descriptor: int,
    *,
    max_bytes: int = _MAX_FRAME_BYTES,
) -> None:
    """Send one framed JSON object and exactly one FD over an AF_UNIX stream."""
    if connection.family != socket.AF_UNIX:
        raise ValueError("Descriptor handoff hanya didukung melalui AF_UNIX.")
    if type(descriptor) is not int or descriptor < 0:
        raise ValueError("File descriptor handoff tidak valid.")
    os.fstat(descriptor)
    frame = _encode_json(value, max_bytes)
    rights = array.array("i", [descriptor])
    sent = connection.sendmsg(
        [frame],
        [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)],
    )
    if sent <= 0:
        raise ConnectionError("Unix socket tidak mengirim frame descriptor.")
    if sent < len(frame):
        connection.sendall(frame[sent:])


def receive_json_with_optional_fd(
    connection: socket.socket,
    *,
    max_bytes: int = _MAX_FRAME_BYTES,
) -> tuple[dict[str, Any], int | None]:
    """Receive one framed JSON object and zero or one close-on-exec FD."""
    if connection.family != socket.AF_UNIX:
        raise ValueError("Descriptor handoff hanya didukung melalui AF_UNIX.")
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_FRAME_BYTES:
        raise ValueError("Batas frame tidak valid.")

    space = socket.CMSG_SPACE(array.array("i").itemsize * 8)
    flags = getattr(socket, "MSG_CMSG_CLOEXEC", 0)
    header_part, ancillary, message_flags, _ = connection.recvmsg(
        _FRAME_LENGTH.size, space, flags
    )
    received: list[int] = []
    try:
        unexpected_ancillary = False
        malformed_rights = False
        for level, kind, payload in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                values = array.array("i")
                if len(payload) % values.itemsize:
                    malformed_rights = True
                usable = len(payload) - (len(payload) % values.itemsize)
                values.frombytes(payload[:usable])
                received.extend(values)
            else:
                unexpected_ancillary = True
        if message_flags & (getattr(socket, "MSG_CTRUNC", 0) | getattr(socket, "MSG_TRUNC", 0)):
            raise ValueError("Ancillary data Unix socket terpotong.")
        if unexpected_ancillary or malformed_rights:
            raise ValueError("Ancillary data Unix socket tidak diizinkan.")
        if len(received) > 1:
            raise ValueError("Handoff tidak boleh membawa lebih dari satu file descriptor.")
        if len(header_part) > _FRAME_LENGTH.size:
            raise ValueError("Header IPC tidak valid.")
        header = header_part + _recv_exact(
            connection, _FRAME_LENGTH.size - len(header_part)
        )
        (length,) = _FRAME_LENGTH.unpack(header)
        if length == 0 or length > max_bytes:
            raise ValueError("Ukuran frame Unix socket tidak diizinkan.")
        payload = _recv_exact(connection, length)
        descriptor = received[0] if received else None
        if descriptor is not None:
            os.set_inheritable(descriptor, False)
        decoded = _decode_json(payload)
        received.clear()
        return decoded, descriptor
    finally:
        for descriptor in received:
            os.close(descriptor)


def receive_json_with_fd(
    connection: socket.socket,
    *,
    max_bytes: int = _MAX_FRAME_BYTES,
) -> tuple[dict[str, Any], int]:
    response, descriptor = receive_json_with_optional_fd(connection, max_bytes=max_bytes)
    if descriptor is None:
        raise ValueError("Handoff wajib membawa tepat satu file descriptor.")
    return response, descriptor
