"""Bounded frame handoff for a single research operation.

The process-local slot keeps pending challenge and outcome frames in memory.
The existing authenticated channel connects the short poll to the same owner
operation. WordPress remains responsible for authenticated authority responses.
"""
from hashlib import sha256
from threading import Condition
import time

import openai_adapter as adapter
from profile_channel import (Channel, ChannelUnavailable, EXTENDED_SESSION_SECONDS,
                              MAX_FRAME, PHASE_SECONDS, SESSION_SECONDS)


class PollFrames:
    """The research bridge uses this transport while a private peer polls it."""

    def __init__(self, initial, *, deadline=None):
        if type(initial) is not bytes or not 0 < len(initial) <= MAX_FRAME:
            raise ChannelUnavailable()
        self._initial = initial
        self._started = time.monotonic()
        self._expires = self._started + SESSION_SECONDS
        self._deadline = deadline
        if deadline is not None:
            self._expires = deadline
        self._condition = Condition()
        self._frames = []
        self._challenge = None
        self._reply = None
        self._finished = False
        self._abandoned = False
        self._limit = 16

    def allow_extended_session(self):
        if self._deadline is None:
            self._expires = self._started + EXTENDED_SESSION_SECONDS

    def send(self, kind, body, *, deadline=None):
        with self._condition:
            if (self._abandoned or time.monotonic() >= self._expires
                    or not 0 < len(body) <= MAX_FRAME or len(self._frames) >= self._limit):
                raise ChannelUnavailable()
            if kind == b'C':
                if self._challenge is not None:
                    raise ChannelUnavailable()
                self._challenge = (body, deadline or time.monotonic() + PHASE_SECONDS)
            elif kind == b'F':
                self._frames.append((kind, body))
            else:
                raise ChannelUnavailable()
            self._condition.notify_all()

    def receive(self, kinds, *, deadline=None):
        with self._condition:
            if kinds == {b'I'} and self._initial is not None:
                initial = self._initial
                self._initial = None
                return b'I', initial
            if kinds != {b'R'} or self._challenge is None:
                raise ChannelUnavailable()
            end = min(self._expires, self._challenge[1], deadline or self._expires)
            while self._reply is None and not self._abandoned:
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._condition.wait(left)
            if self._reply is None or self._abandoned or time.monotonic() >= end:
                self._challenge = None
                self._reply = None
                raise ChannelUnavailable()
            reply = self._reply
            self._reply = None
            self._challenge = None
            return b'R', reply

    def exchange(self, sock, key):
        """Answer one mutually authenticated local poll without waiting for a stage.

        The peer obtains the challenge over this channel, checks current
        WordPress authority, and returns its reply in a later poll. Repeated
        polls can read the same challenge until a matching reply arrives.
        """
        with Channel(sock, key, server=True, deadline=min(self._expires, time.monotonic() + 3)) as channel:
            kind, payload = channel.receive({b'I', b'R'})
            with self._condition:
                now = time.monotonic()
                delivered = False
                if self._abandoned or now >= self._expires:
                    raise ChannelUnavailable()
                if kind == b'R':
                    packet = adapter.decode(payload, MAX_FRAME)
                    adapter.fields(packet, ('challenge_sha256', 'reply'))
                    if (not self._challenge or self._reply is not None or now >= self._challenge[1]
                            or packet['challenge_sha256'] != sha256(self._challenge[0]).hexdigest()):
                        raise ChannelUnavailable()
                    self._reply = adapter.canonical(packet['reply'])
                    self._condition.notify_all()
                    frame = (b'F', b'{"state":"accepted"}')
                else:
                    packet = adapter.decode(payload, MAX_FRAME)
                    adapter.fields(packet, ('frame',))
                    cursor = packet['frame']
                    if type(cursor) is not int or not 0 <= cursor <= self._limit:
                        raise ChannelUnavailable()
                    if self._challenge and self._reply is None and now < self._challenge[1]:
                        frame = (b'C', self._challenge[0])
                    elif self._finished and cursor < len(self._frames):
                        frame = self._frames[cursor]
                    else:
                        state = b'{"state":"finished"}' if self._finished else b'{"state":"running"}'
                        frame = (b'F', state)
                        delivered = self._finished and cursor == len(self._frames)
            channel.send(*frame)
            return delivered

    def finish(self):
        with self._condition:
            self._finished = True
            self._expires = min(self._expires, time.monotonic() + 120)
            self._condition.notify_all()

    def abandon(self):
        with self._condition:
            self._abandoned = True
            self._condition.notify_all()

def run_polled(listener, key, initial, open_owner, *, deadline=None, termination=None, hosted_activation=None):
    """Run a one-shot worker under the hosting process's absolute deadline.

    Abandoning the poller wakes authority waits. The host supervises this
    entire process through the bounded settlement interval.
    """
    import socket
    from threading import Thread

    from live_execution import provider_dispatch_deadline, provider_termination_deadline
    from profile_service_bridge import serve_channel

    frames = PollFrames(initial, deadline=deadline)

    def run():
        token = provider_dispatch_deadline.set(deadline)
        termination_token = provider_termination_deadline.set(termination)
        try:
            with open_owner() as owner:
                serve_channel(frames, owner, hosted_activation=hosted_activation)
        except Exception:
            # The ledger owns unfinished work. Absence of an outcome does not
            # authorize a retry or imply that a charge did not occur.
            pass
        finally:
            provider_termination_deadline.reset(termination_token)
            provider_dispatch_deadline.reset(token)
            frames.finish()

    worker = Thread(target=run, name='research-operation')
    worker.start()
    try:
        listener.settimeout(0.25)
        while time.monotonic() < frames._expires:
            try:
                peer, _ = listener.accept()
            except socket.timeout:
                continue
            with peer:
                try:
                    if frames.exchange(peer, key):
                        return
                except (ChannelUnavailable, ValueError):
                    continue
    finally:
        frames.abandon()
        listener.close()
        worker.join()
