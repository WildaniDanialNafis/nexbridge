import array
import os
import socket
import struct
import tempfile
import unittest
from unittest.mock import patch

from nexbridge_agent.unix_ipc import receive_json_with_optional_fd


class UnixIPCAdversarialDescriptorTests(unittest.TestCase):
    def _send_raw(self, sender: socket.socket, payload: bytes, descriptors: list[int]) -> None:
        frame = struct.pack("!I", len(payload)) + payload
        rights = array.array("i", descriptors)
        sent = sender.sendmsg(
            [frame],
            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)],
        )
        self.assertEqual(sent, len(frame))

    def test_rejects_multiple_descriptors_and_closes_every_received_copy(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with tempfile.TemporaryFile() as first, tempfile.TemporaryFile() as second:
            closed: list[int] = []
            original_close = os.close

            def tracked_close(descriptor: int) -> None:
                closed.append(descriptor)
                original_close(descriptor)

            try:
                self._send_raw(
                    left,
                    b'{"workspace_id":"opaque-workspace"}',
                    [first.fileno(), second.fileno()],
                )
                with patch("nexbridge_agent.unix_ipc.os.close", side_effect=tracked_close):
                    with self.assertRaisesRegex(ValueError, "lebih dari satu"):
                        receive_json_with_optional_fd(right)
                self.assertEqual(len(closed), 2)
                self.assertEqual(len(set(closed)), 2)
            finally:
                left.close()
                right.close()

    def test_invalid_json_closes_received_descriptor(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with tempfile.TemporaryFile() as source:
            closed: list[int] = []
            original_close = os.close

            def tracked_close(descriptor: int) -> None:
                closed.append(descriptor)
                original_close(descriptor)

            try:
                self._send_raw(left, b'{"broken":', [source.fileno()])
                with patch("nexbridge_agent.unix_ipc.os.close", side_effect=tracked_close):
                    with self.assertRaises(ValueError):
                        receive_json_with_optional_fd(right)
                self.assertEqual(len(closed), 1)
                with self.assertRaises(OSError):
                    os.fstat(closed[0])
            finally:
                left.close()
                right.close()

    def test_invalid_frame_length_closes_received_descriptor(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with tempfile.TemporaryFile() as source:
            closed: list[int] = []
            original_close = os.close

            def tracked_close(descriptor: int) -> None:
                closed.append(descriptor)
                original_close(descriptor)

            try:
                left.sendmsg(
                    [struct.pack("!I", 0)],
                    [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [source.fileno()]))],
                )
                with patch("nexbridge_agent.unix_ipc.os.close", side_effect=tracked_close):
                    with self.assertRaisesRegex(ValueError, "Ukuran frame"):
                        receive_json_with_optional_fd(right)
                self.assertEqual(len(closed), 1)
                with self.assertRaises(OSError):
                    os.fstat(closed[0])
            finally:
                left.close()
                right.close()


if __name__ == "__main__":
    unittest.main()
