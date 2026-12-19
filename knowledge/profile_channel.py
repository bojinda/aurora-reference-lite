"""Private, one-invocation Unix stream. Not a listener, route or credential store.

Mutual HMAC proof with fresh nonces; authenticated directional sequence numbers.
The caller must provision a private socket directory and a dedicated 32-byte key.
Filesystem isolation supplies confidentiality; this is not an encrypted channel.
No browser-provided channel frames, network fallback, or automatic reconnect.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import socket
import struct
import time

MAX_FRAME = 512_000
SESSION_SECONDS = 540.0
EXTENDED_SESSION_SECONDS = 1020.0
HANDSHAKE_SECONDS = 5.0
PHASE_SECONDS = 15.0
DOMAIN = b'tcrc-profile-channel-v1\x00'
HEADER = struct.Struct('!cII')
KINDS = frozenset((b'I', b'C', b'R', b'F', b'D'))


class ChannelUnavailable(RuntimeError):
    def __init__(self):
        super().__init__('private_research_channel_unavailable')


def _require(ok):
    if not ok:
        raise ChannelUnavailable()


class Channel:
    """Owns one connected AF_UNIX stream. Close on any protocol or I/O error."""
    def __init__(self, sock, key, *, server, deadline=None):
        self._sock = sock
        self._key = b''
        self._closed = False
        self._started = time.monotonic()
        self._deadline = self._started + SESSION_SECONDS if deadline is None else deadline
        self._frame_limit = 12
        self._send_seq = self._receive_seq = 0
        self._server = server
        try:
            _require(type(server) is bool and isinstance(sock, socket.socket)
                     and sock.family == socket.AF_UNIX
                     and sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) == socket.SOCK_STREAM
                     and type(key) is bytes and len(key) == 32)
            sock.getpeername()
            self._key = key
            self._handshake(min(self._deadline, time.monotonic() + HANDSHAKE_SECONDS))
        except Exception:
            self.close()
            raise ChannelUnavailable() from None

    def __repr__(self):
        return 'Channel(<private>)'

    def allow_extended_session(self):
        self._deadline = self._started + EXTENDED_SESSION_SECONDS
        self._frame_limit = 16

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._closed = True
        self._key = b''
        try:
            self._sock.close()
        except Exception:
            pass

    def _mac(self, data):
        return hmac.digest(self._key, DOMAIN + data, hashlib.sha256)

    def _remaining(self, deadline):
        remaining = min(self._deadline, deadline) - time.monotonic()
        _require(not self._closed and remaining > 0)
        return remaining

    def _read(self, size, deadline):
        out = bytearray()
        while len(out) < size:
            self._sock.settimeout(self._remaining(deadline))
            block = self._sock.recv(min(65536, size - len(out)))
            _require(bool(block))
            out.extend(block)
        self._remaining(deadline)
        return bytes(out)

    def _write(self, data, deadline):
        self._sock.settimeout(self._remaining(deadline))
        self._sock.sendall(data)
        self._remaining(deadline)

    def _handshake(self, deadline):
        if self._server:
            client = self._read(32, deadline)
            server = secrets.token_bytes(32)
            self._session = client + server
            self._write(server + self._mac(b'S' + self._session), deadline)
            _require(hmac.compare_digest(self._read(32, deadline), self._mac(b'A' + self._session)))
        else:
            client = secrets.token_bytes(32)
            self._write(client, deadline)
            reply = self._read(64, deadline)
            self._session = client + reply[:32]
            _require(hmac.compare_digest(reply[32:], self._mac(b'S' + self._session)))
            self._write(self._mac(b'A' + self._session), deadline)
        # Prove the server verified the client's proof before releasing the intent.
        ready = self._mac(b'K' + self._session)
        if self._server:
            self._write(ready, deadline)
        else:
            _require(hmac.compare_digest(self._read(32, deadline), ready))

    def _tag(self, from_server, header, body):
        return self._mac(b'F' + self._session + (b'S' if from_server else b'C') + header + body)

    def send(self, kind, body, *, deadline=None):
        try:
            end = min(self._deadline, time.monotonic() + PHASE_SECONDS) if deadline is None else deadline
            _require(kind in KINDS and type(body) is bytes and 0 < len(body) <= MAX_FRAME
                     and self._send_seq < self._frame_limit)
            header = HEADER.pack(kind, self._send_seq, len(body))
            self._write(header + body + self._tag(self._server, header, body), end)
            self._send_seq += 1
        except Exception:
            self.close()
            raise ChannelUnavailable() from None

    def receive(self, allowed, *, deadline=None):
        try:
            end = min(self._deadline, time.monotonic() + PHASE_SECONDS) if deadline is None else deadline
            header = self._read(HEADER.size, end)
            kind, seq, size = HEADER.unpack(header)
            _require(kind in KINDS and kind in allowed and seq == self._receive_seq < self._frame_limit
                     and 0 < size <= MAX_FRAME)
            body = self._read(size, end)
            tag = self._read(32, end)
            _require(hmac.compare_digest(tag, self._tag(not self._server, header, body)))
            self._receive_seq += 1
            return kind, body
        except Exception:
            self.close()
            raise ChannelUnavailable() from None
