# SPDX-License-Identifier: GPL-3.0-or-later
"""Framing and mutual HMAC handshake. Mirror of src/proto.rs (see its doc for the exchange)."""

import hashlib
import hmac
import secrets
import struct
import time

MAX_FRAME = 16 << 20
MAGIC = b"bmcp1"
NONCE_LEN = 32
TAG_LEN = 32


class ProtocolError(Exception):
    pass


def recv_exact(sock, n, deadline=None):
    """Reads exactly n bytes; with a `time.monotonic()` deadline, the whole read must end by it."""
    buf = bytearray()
    while len(buf) < n:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise ProtocolError("deadline exceeded")
            sock.settimeout(left)
        chunk = sock.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise ProtocolError("connection closed")
        buf += chunk
    return bytes(buf)


def read_frame(sock, max_len=MAX_FRAME, deadline=None):
    (n,) = struct.unpack(">I", recv_exact(sock, 4, deadline))
    if n > max_len:
        raise ProtocolError("frame too large")
    return recv_exact(sock, n, deadline)


def write_frame(sock, data):
    if len(data) > MAX_FRAME:
        raise ProtocolError("frame too large")
    sock.sendall(struct.pack(">I", len(data)) + data)


def proof(key, role, first, second):
    return hmac.new(key, b"bmcp1/" + role + first + second, hashlib.sha256).digest()


def server_handshake(sock, key, deadline):
    """Raises ProtocolError unless the peer proves it holds `key` before `deadline`; then
    proves it back."""
    ns = secrets.token_bytes(NONCE_LEN)
    sock.settimeout(max(deadline - time.monotonic(), 0.001))
    write_frame(sock, MAGIC + ns)
    msg = read_frame(sock, NONCE_LEN + TAG_LEN, deadline)
    nc, tag = msg[:NONCE_LEN], msg[NONCE_LEN:]
    if len(msg) != NONCE_LEN + TAG_LEN or not hmac.compare_digest(tag, proof(key, b"client", ns, nc)):
        raise ProtocolError("authentication failed")
    write_frame(sock, proof(key, b"server", nc, ns))
