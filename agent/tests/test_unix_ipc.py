import json
import os
import socket
import struct
import tempfile
import unittest

from nexbridge_agent.unix_ipc import (
    peer_credentials,
    receive_json,
    receive_json_with_fd,
    require_peer_uid,
    send_json,
    send_json_with_fd,
)


class UnixIPCTest(unittest.TestCase):
    def test_reads_kernel_peer_credentials(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            peer = peer_credentials(left)
            self.assertEqual(peer.uid, os.getuid())
            self.assertGreater(peer.pid, 0)
        finally:
            left.close()
            right.close()

    def test_rejects_wrong_peer_uid(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with self.assertRaises(PermissionError):
                require_peer_uid(left, os.getuid() + 1)
        finally:
            left.close()
            right.close()

    def test_round_trips_bounded_json_frame(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(left, {"type": "approval_request", "request_id": "ipc-1"})
            self.assertEqual(
                receive_json(right),
                {"type": "approval_request", "request_id": "ipc-1"},
            )
        finally:
            left.close()
            right.close()

    def test_rejects_oversized_frame_before_reading_payload(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            left.sendall(struct.pack("!I", 65537))
            with self.assertRaisesRegex(ValueError, "Ukuran frame"):
                receive_json(right)
        finally:
            left.close()
            right.close()

    def test_rejects_duplicate_json_keys(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            payload = b'{"role":"agent","role":"executor"}'
            left.sendall(struct.pack("!I", len(payload)) + payload)
            with self.assertRaisesRegex(ValueError, "duplikat"):
                receive_json(right)
        finally:
            left.close()
            right.close()

    def test_rejects_non_finite_json_values(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            payload = b'{"expires_at":NaN}'
            left.sendall(struct.pack("!I", len(payload)) + payload)
            with self.assertRaisesRegex(ValueError, "numerik"):
                receive_json(right)
        finally:
            left.close()
            right.close()

    def test_rejects_non_object_json(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            payload = json.dumps(["not", "an", "object"]).encode()
            left.sendall(struct.pack("!I", len(payload)) + payload)
            with self.assertRaisesRegex(ValueError, "objek JSON"):
                receive_json(right)
        finally:
            left.close()
            right.close()

    def test_round_trips_one_close_on_exec_descriptor(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with tempfile.TemporaryFile() as source:
            source.write(b"workspace-fd")
            source.flush()
            try:
                send_json_with_fd(left, {"workspace_id": "opaque-workspace"}, source.fileno())
                payload, received_fd = receive_json_with_fd(right)
                try:
                    self.assertEqual(payload, {"workspace_id": "opaque-workspace"})
                    self.assertFalse(os.get_inheritable(received_fd))
                    os.lseek(received_fd, 0, os.SEEK_SET)
                    self.assertEqual(os.read(received_fd, 32), b"workspace-fd")
                finally:
                    os.close(received_fd)
            finally:
                left.close()
                right.close()

    def test_descriptor_receiver_rejects_json_without_fd(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(left, {"workspace_id": "opaque-workspace"})
            with self.assertRaisesRegex(ValueError, "tepat satu"):
                receive_json_with_fd(right)
        finally:
            left.close()
            right.close()


if __name__ == "__main__":
    unittest.main()
