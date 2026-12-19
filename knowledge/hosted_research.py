"""One detached supervisor for one managed Ask, with no restart path."""

from base64 import urlsafe_b64encode
from contextlib import contextmanager
import fcntl
import json
import os
import re
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

import openai_adapter as adapter
from profile_channel import EXTENDED_SESSION_SECONDS, MAX_FRAME

SETTLEMENT_SECONDS = 15
MAX_WORKER_INPUT = MAX_FRAME + 1024
MAX_LAUNCH = MAX_WORKER_INPUT + 3_500_000
LIFETIME_LOCK = 'lifetime.lock'
FILES = ('state', 'next', 'poll.lock', LIFETIME_LOCK)
SOCKET_PATH_LIMIT = 107
LEGACY_SLOT = re.compile(r'ask-[a-f0-9]{32}')
COMPACT_SLOT = re.compile(r'ask-[A-Za-z0-9_-]{21}[AQgw]')


def slot_path(temp, operation):
    """Encode all 128 bits of the existing operation ID into its directory name."""
    from usage_ledger import opaque_id

    name = urlsafe_b64encode(bytes.fromhex(opaque_id(operation))).rstrip(b'=').decode('ascii')
    slot = temp / ('ask-' + name)
    path = str(slot / 's')
    adapter.require(re.fullmatch(r'/[a-zA-Z0-9_./-]+', path), 'invalid_socket_path')
    adapter.require(len(os.fsencode(path)) <= SOCKET_PATH_LIMIT, 'socket_path_too_long')
    return slot


def launch(release, data, release_id, operation, deadline, owner_fd=3, guest_network=None):
    from guest_admission import admission
    from profile_authority import _subject
    from usage_ledger import Refused

    slot = slot_path(data / 'tmp', operation)
    cleanup_abandoned(data, owner_fd)
    raw = sys.stdin.buffer.read(MAX_LAUNCH + 1)
    request = adapter.decode(raw, MAX_LAUNCH)
    initial = request['worker']['initial']
    subject = _subject(initial['subject'], initial['mode'])
    adapter.require(subject.guest == (guest_network is not None) and initial['request_id'] == operation,
                    'invalid_launch_subject')
    if subject.guest:
        try:
            admission(data, owner_fd, account=subject.account, network=guest_network)
        except Refused as error:
            return {'error': error.reason}
        except (OSError, ValueError):
            return {'error': 'guest_busy'}
    with tempfile.TemporaryFile(dir=slot.parent) as payload:
        payload.write(raw)
        payload.seek(0)
        supervisor = subprocess.Popen(
            command(release, data, release_id, 'supervise-research', operation, deadline),
            cwd=release, start_new_session=True, pass_fds=(owner_fd,),
            stdin=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'TMPDIR': str(data / 'tmp')},
        )
    until = min(deadline, time.monotonic() + 2)
    while time.monotonic() < until and supervisor.poll() is None:
        if (slot / 'poll.lock').exists():
            return {'started': True}
        time.sleep(0.02)
    return {'error': 'launch_unconfirmed'}


def command(release, data, release_id, mode, operation, deadline):
    return [sys.executable, '-I', '-S', '-B', release / 'knowledge/managed_backend.py',
            mode, release, data, release_id, operation, str(deadline)]


def cleanup(slot):
    # A poll may still be committing its private checkpoint. Leave the slot
    # for the fenced sweep if the request has not finished yet.
    try:
        poll_lock = (slot / 'poll.lock').open('rb')
    except FileNotFoundError:
        poll_lock = None
    try:
        if poll_lock is not None:
            fcntl.flock(poll_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        socket_name = 'socket' if LEGACY_SLOT.fullmatch(slot.name) else 's'
        for name in (socket_name, *FILES):
            (slot / name).unlink(missing_ok=True)
        slot.rmdir()
    except (BlockingIOError, FileNotFoundError):
        pass
    finally:
        if poll_lock is not None:
            poll_lock.close()


def cleanup_abandoned(data, owner_fd):
    from managed_provider import held_owner

    held_owner(data / 'provider', owner_fd)
    oldest = time.time() - EXTENDED_SESSION_SECONDS - SETTLEMENT_SECONDS
    try:
        entries = os.scandir(data / 'tmp')
    except FileNotFoundError:
        return
    with entries:
        for entry in entries:
            if (not entry.is_dir(follow_symlinks=False) or
                    not (COMPACT_SLOT.fullmatch(entry.name) or LEGACY_SLOT.fullmatch(entry.name))):
                continue
            slot = Path(entry.path)
            try:
                try:
                    guard = (slot / LIFETIME_LOCK).open('rb')
                except FileNotFoundError:
                    # Earlier releases did not have a separate result-lifetime
                    # lock. Allow their entire delivery period to elapse.
                    if entry.stat(follow_symlinks=False).st_mtime < oldest:
                        cleanup(slot)
                else:
                    with guard:
                        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        cleanup(slot)
            except (BlockingIOError, FileNotFoundError):
                continue


def supervise(release, data, release_id, operation, deadline, owner_fd=3):
    slot = slot_path(data / 'tmp', operation)
    child = None
    created = False
    guard = None
    try:
        if time.monotonic() >= deadline:
            return {}
        request = adapter.decode(sys.stdin.buffer.read(MAX_LAUNCH + 1), MAX_LAUNCH)
        adapter.fields(request, ('state', 'worker'))
        # Retain PHP's original field order in its continuation. It uses
        # strict comparisons with reconstructed WordPress snapshots.
        state = json.dumps(request['state'], ensure_ascii=False, separators=(',', ':')).encode()
        worker = adapter.canonical(request['worker'])
        adapter.require(len(state) <= 3_500_000 and len(worker) <= MAX_WORKER_INPUT, 'invalid_launch_size')
        slot.mkdir(mode=0o700)
        created = True
        # Result delivery can outlive exclusive accounting ownership. Keep
        # this process-lifetime lock separate from the PHP request mutex.
        guard = (slot / LIFETIME_LOCK).open('xb')
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (slot / 'state').write_bytes(state)
        with tempfile.TemporaryFile(dir=slot.parent) as input_file:
            input_file.write(worker)
            input_file.seek(0)
            child = subprocess.Popen(
                command(release, data, release_id, 'run-research', operation, deadline),
                cwd=slot, start_new_session=True, pass_fds=(owner_fd, guard.fileno()),
                env={**os.environ, 'TCRC_ASK_SUPERVISOR_PID': str(os.getpid())},
                stdin=input_file, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        (slot / 'poll.lock').touch(mode=0o600)
        os.close(owner_fd)
        end = deadline + SETTLEMENT_SECONDS
        while time.monotonic() < end:
            # Leave the leader waitable until the group has been stopped.
            # A reaped leader's PID can be reused before killpg.
            if os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                break
            time.sleep(min(0.1, max(0, end - time.monotonic())))
    finally:
        if child is not None:
            # Also terminate surviving provider descendants after unexpected
            # executor death. Their inherited descriptor fences recovery.
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
        try:
            if created:
                cleanup(slot)
        finally:
            if guard is not None:
                guard.close()
    return {}


def run(release, data, operation, deadline, owner_fd=3):
    from profile_indexed import IndexedResearchOwner
    from profile_poll import run_polled

    # The child also fences its own lifetime if the detached supervisor is
    # terminated. Normal cleanup and descendant reaping belong to the supervisor.
    termination = deadline + SETTLEMENT_SECONDS
    remaining = termination - time.monotonic()
    if remaining <= 0:
        return {}
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, remaining)
    request = adapter.decode(sys.stdin.buffer.read(MAX_WORKER_INPUT + 1), MAX_WORKER_INPUT)
    adapter.fields(request, ('key', 'project', 'initial', 'activation'))
    adapter.require(request['initial']['request_id'] == operation, 'invalid_operation')
    key = bytes.fromhex(request['key'])
    adapter.require(len(key) == 32, 'invalid_operation')

    @contextmanager
    def open_owner():
        try:
            owner = IndexedResearchOwner(data / 'provider', workspace=data / 'documents',
                                         vectors=data / 'indexes', tokenizer=release / 'cl100k_base.tiktoken',
                                         project=request['project'], managed=True, owner_fd=owner_fd)
        finally:
            os.close(owner_fd)
        with owner:
            activation = owner.activation(adapter.canonical(request['initial']['policy']), request['initial']['hybrid'])
            adapter.require(activation.identity == request['activation'], 'profile_changed')
            yield owner

    slot = slot_path(data / 'tmp', operation)
    supervisor = int(os.environ['TCRC_ASK_SUPERVISOR_PID'])
    try:
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(slot / 's'))
            listener.listen(4)
            run_polled(listener, key, adapter.canonical(request['initial']), open_owner,
                       deadline=deadline, termination=termination, hosted_activation=request['activation'])
    finally:
        if os.getppid() != supervisor:
            cleanup(slot)
    return {}


def dispatch(mode, release, data, release_id, extra):
    from document_intake import private_dir

    operation, raw_deadline, *network = extra
    adapter.require(not network or mode == 'launch-research' and len(network) == 1, 'invalid_guest_network')
    deadline = float(raw_deadline)
    adapter.require(0 < deadline <= time.monotonic() + EXTENDED_SESSION_SECONDS,
                    'invalid_research_deadline')
    temp = private_dir(data / 'tmp')
    slot = slot_path(temp, operation)
    if mode == 'run-research':
        private_dir(slot)
    if mode == 'launch-research':
        return launch(release, data, release_id, operation, deadline, guest_network=network[0] if network else None)
    if mode == 'supervise-research':
        return supervise(release, data, release_id, operation, deadline)
    return run(release, data, operation, deadline)
