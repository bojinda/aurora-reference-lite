"""Bounded guest launch counters protected by the existing provider owner lock."""
import json
import os
import re
import tempfile
import time

from document_intake import read_file
from usage_ledger import Refused

WINDOW = 60
SESSION_LIMIT = 4
NETWORK_LIMIT = 24
MAX_KEYS = 4096
STATE = '.guest-admission.json'
KEY = re.compile(r'(?:s:-[1-9][0-9]{0,18}|n:[0-9a-f]{64})\Z')


def admission(data, owner_fd, *, account=None, network=None):
    """Count an Ask before launching its worker, or expire old counters."""
    from managed_provider import held_owner

    held_owner(data / 'provider', owner_fd)
    directory = data / 'tmp'
    path = directory / STATE
    now = int(time.time())
    try:
        counters = json.loads(read_file(path, 512_000))
    except FileNotFoundError:
        counters = {}
    if (not isinstance(counters, dict) or len(counters) > MAX_KEYS or
            any(not KEY.fullmatch(key) or not isinstance(pair, list) or len(pair) != 2 or
                type(pair[0]) is not int or type(pair[1]) is not int or not 1 <= pair[1] <= NETWORK_LIMIT
                for key, pair in counters.items())):
        raise ValueError('guest_admission_invalid')
    active = {key: pair.copy() for key, pair in counters.items() if now < pair[0] <= now + WINDOW}
    if account is not None:
        if type(account) is not int or account >= 0 or not re.fullmatch(r'[a-f0-9]{64}', network or ''):
            raise ValueError('guest_admission_invalid')
        limits = ((f's:{account}', SESSION_LIMIT), ('n:' + network, NETWORK_LIMIT))
        if (len(active) + sum(key not in active for key, _ in limits) > MAX_KEYS or
                any(active.get(key, [0, 0])[1] >= cap for key, cap in limits)):
            raise Refused('guest_throttled')
        for key, _ in limits:
            values = active.setdefault(key, [now + WINDOW, 0])
            values[1] += 1
    if not active:
        path.unlink(missing_ok=True)
    elif active != counters:
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.guest-admission-', delete=False) as stream:
            staged = stream.name
            try:
                stream.write(json.dumps(active, separators=(',', ':')).encode())
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(staged, path)
            finally:
                if os.path.exists(staged):
                    os.unlink(staged)
    return bool(active)
