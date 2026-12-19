"""Fictional checks for guest isolation and the existing exclusive launch lock."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from guest_admission import admission, NETWORK_LIMIT, SESSION_LIMIT, STATE, WINDOW
from quota_admin import Administrator, Subject
from usage_ledger import Refused


class GuestAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for folder in ('tmp', 'provider'):
            (self.root / folder).mkdir(mode=0o700)
        self.owner = self.root / 'provider/owner.lock'
        self.owner.touch(mode=0o600)
        self.network = 'a' * 64
        self.time = self.enterContext(patch('guest_admission.time.time', return_value=120))

    def admit(self, account=None, network=None):
        with self.owner.open('rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                return admission(self.root, lock.fileno(), account=account, network=network)
            except Refused as error:
                self.assertEqual(error.reason, 'guest_throttled')
                return False

    def test_session_namespace(self):
        Subject(-1, ('guest',), ('standard',)).validate()
        for subject in (Subject(1, ('guest',), ('standard',)), Subject(-1, ('administrator',), ('standard',)),
                        Subject(-1, ('guest',), ('standard', 'advanced'))):
            with self.assertRaises(Refused):
                subject.validate()
        with self.assertRaises(Refused):
            Administrator(-1, True).require()

    def test_concurrent_session_requests_and_expiry(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: self.admit(-1, self.network), range(12)))
        self.assertEqual(outcomes.count(True), SESSION_LIMIT)
        path = self.root / 'tmp' / STATE
        counters = json.loads(path.read_bytes())
        self.assertEqual(counters['s:-1'], [120 + WINDOW, SESSION_LIMIT])
        self.assertTrue(self.admit(-2, self.network))
        self.time.return_value = 120 + WINDOW
        self.assertFalse(self.admit())
        self.assertFalse(path.exists())
        self.assertTrue(self.admit(-1, self.network))

    def test_new_sessions_share_the_network_window(self):
        for account in range(-1, -NETWORK_LIMIT-1, -1):
            self.assertTrue(self.admit(account, self.network))
        self.assertFalse(self.admit(-100, self.network))
        self.assertTrue(self.admit(-100, 'b' * 64))


if __name__ == '__main__':
    unittest.main()
