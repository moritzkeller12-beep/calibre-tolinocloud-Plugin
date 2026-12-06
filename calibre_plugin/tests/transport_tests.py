"""Tests for the dependency-free WebSocket framing transport."""
import base64
import hashlib
import socket
import struct
import threading
import unittest
from unittest.mock import patch

from ..cdp_transport import _Ws


GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def server_reply(request, accept=None, upgrade=b"websocket",
                 connection=b"Upgrade",
                 status=b"HTTP/1.1 101 Switching Protocols"):
    key = b""
    for line in request.split(b"\r\n"):
        if line.lower().startswith(b"sec-websocket-key:"):
            key = line.split(b":", 1)[1].strip()
    digest = base64.b64encode(hashlib.sha1(key + GUID).digest())
    return (b"%s\r\nUpgrade: %s\r\nConnection: %s\r\n"
            b"Sec-WebSocket-Accept: %s\r\n\r\n"
            % (status, upgrade, connection,
               digest if accept is None else accept))


class FakeSocket:

    def __init__(self, reply_factory):
        self.reply = None
        self.reply_factory = reply_factory
        self.sent = b""
        self.closed = False

    def sendall(self, data):
        self.sent += data

    def settimeout(self, value):
        self.timeout = value

    def recv(self, size):
        if self.reply is None:
            self.reply = self.reply_factory(self.sent)
        chunk, self.reply = self.reply[:size], self.reply[size:]
        return chunk

    def close(self):
        self.closed = True


class HandshakeTests(unittest.TestCase):

    def handshake(self, **options):
        self.sock = FakeSocket(
            reply_factory=lambda request: server_reply(request, **options))
        with patch("calibre_plugin.cdp_transport.socket.create_connection",
                   return_value=self.sock):
            return _Ws.connect("127.0.0.1", 9222, "/devtools/page/x",
                               timeout=2)

    def test_a_complete_handshake_opens_the_connection(self):
        ws = self.handshake()
        self.assertIsInstance(ws, _Ws)
        self.assertIn(b"GET /devtools/page/x HTTP/1.1", self.sock.sent)
        self.assertIn(b"Sec-WebSocket-Key: ", self.sock.sent)
        self.assertIn(b"Sec-WebSocket-Version: 13", self.sock.sent)
        self.assertFalse(self.sock.closed)


class WebSocketTransportTests(unittest.TestCase):
    def socket_pair(self, timeout=None):
        left, right = socket.socketpair()
        left.setblocking(True)
        right.setblocking(True)
        if timeout: right.settimeout(timeout)
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        return left, right


    @staticmethod
    def _read_frame(sock):
        def read_exact(count):
            data = b""
            while len(data) < count:
                chunk = sock.recv(count - len(data))
                if not chunk:
                    raise AssertionError("socket closed before frame was read")
                data += chunk
            return data

        header = read_exact(2)
        length = header[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", read_exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", read_exact(8))[0]
        masked = bool(header[1] & 0x80)
        mask = read_exact(4) if masked else b""
        payload = read_exact(length) if length else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return header[0] & 0x0F, bool(header[0] & 0x80), masked, payload

    def test_ping_gets_a_masked_pong_and_unsolicited_pong_is_ignored(self):
        left, right = self.socket_pair(timeout=3)
        ready = threading.Event()
        seen = []

        def frame(opcode, payload):
            return bytes([0x80 | opcode, len(payload)]) + payload

        def server():
            ready.wait(3)
            right.sendall(frame(0xA, b"unsolicited-pong"))
            right.sendall(frame(0x9, b"ping-data"))
            right.sendall(frame(0x1, b'{"id": 5}'))
            seen.append(self._read_frame(right))

        thread = threading.Thread(target=server)
        thread.start()
        ready.set()
        try:
            self.assertEqual({"id": 5}, _Ws(left).recv_json(timeout=3))
        finally:
            thread.join(3)
        self.assertEqual(1, len(seen))
        self.assertEqual(0xA, seen[0][0])
        self.assertTrue(seen[0][2])
        self.assertEqual(b"ping-data", seen[0][3])
