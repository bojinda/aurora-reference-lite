"""The packaged ledger starts with empty history and no spending authority."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import sqlite3
from threading import Barrier
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from embedding_ledger import EmbeddingLedger, Stage
from live_execution import QUALIFICATION_RID
from managed_provider import management_state
from profile_live import FRESH_INVENTORY, historical_digest
from quota_admin import Administrator, EMPTY, Subject
from usage_ledger import Limits, Rates, Refused, Units


class SiteGroundAccountingTests(unittest.TestCase):
    def test_fresh_ledger_has_current_inventory_and_refuses_reprovision(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'live.sqlite'
            ledger = EmbeddingLedger.create_initial(path, 'UTC')
            with ledger._transaction() as db:
                ledger._verify_binding_inventory(db)
                control = db.execute('SELECT paused, fault, limits FROM control').fetchone()
                self.assertEqual((control['paused'], control['fault']), (1, ''))
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 8)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM requests').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM embedding_stage').fetchone()[0], 0)
                row = db.execute('SELECT * FROM live_profile_migration').fetchone()
                self.assertEqual(row['legacy_inventory_sha256'], FRESH_INVENTORY)
                self.assertEqual(row['historical_sha256'], historical_digest(db, fresh=True))
            before = path.read_bytes()
            with self.assertRaises(FileExistsError):
                EmbeddingLedger.create_initial(path, 'UTC')
            self.assertEqual(path.read_bytes(), before)

    def test_spending_view_distinguishes_initial_choice_from_prior_restrictions(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        provider = root / 'data' / 'provider'
        provider.mkdir(parents=True, mode=0o700)
        ledger = EmbeddingLedger.create_initial(provider / 'live.sqlite', 'UTC')
        fresh = management_state(ledger, provider)
        self.assertTrue(fresh['initial_query_policy'])
        self.assertEqual(fresh['policy'], EMPTY)

        legacy = dict(standard_default={'daily':3, 'monthly':25}, roles={}, overrides={})
        with patch('managed_provider.archived_query_policy', return_value=legacy):
            restored = management_state(ledger, provider)
        self.assertFalse(restored['initial_query_policy'])
        self.assertEqual(restored['archived_query_policy'], legacy)

        owner = Administrator(1, True)
        ledger.admin_save_policy(owner, '1'*32, 1, legacy)
        predecessor = management_state(ledger, provider)
        self.assertFalse(predecessor['initial_query_policy'])
        self.assertEqual(predecessor['policy'], legacy)
        with self.assertRaisesRegex(Refused, 'query_policy_review_required'):
            ledger.save_daily_query_limit(owner, '2'*32, predecessor['policy_revision'], None, reviewed=False)

    def test_fresh_history_cannot_accept_the_legacy_request(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript('CREATE TABLE requests(request_id); CREATE TABLE live_binding(request_id);')
            db.execute('INSERT INTO requests VALUES(?)', (QUALIFICATION_RID,))
            with self.assertRaises(ValueError):
                historical_digest(db, fresh=True)


class DailyQueryTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = datetime(2026, 12, 16, 4, 59, 58, tzinfo=timezone.utc)
        self.ledger = EmbeddingLedger.create_initial(directory / 'live.sqlite', 'America/Toronto')
        self.ledger.clock = lambda: self.now
        self.admin = Administrator(1, True)
        self.rates = Rates('fictional', 1_000_000, 1_000_000, 0)
        self.plan = Stage(self.rates, Units(10, 10), None, 'answer')
        self.bound = Stage(self.rates, Units(10, 10), 'b'*64, 'answer')
        with self.ledger._transaction() as db:
            db.execute('UPDATE control SET limits=?', (Limits(10000, 10000, 0, self.rates, None).encode(),))
            self.ledger._advance_fresh_baseline(db)
            row, _, utc, _, _ = self.ledger._state(db)
            self.ledger.save_provider_funding(db, row, actor=1, utc=utc,
                                              connections=['openai-default'], project='proj_fixture')
            db.execute('INSERT INTO embedding_activation VALUES (1,?,1)', ('a'*64,))

    def set_limit(self, limit):
        with self.ledger._transaction() as db:
            db.execute('UPDATE control SET paused=1')
            revision = self.ledger._policy(db)[0]
        self.ledger.save_daily_query_limit(self.admin, f'{revision:032x}', revision, limit, reviewed=True)
        with self.ledger._transaction() as db:
            self.assertTrue(self.ledger._resume_mode_eligible(db,'standard'))
            self.assertFalse(self.ledger._resume_mode_eligible(db,'advanced'))
            db.execute('UPDATE control SET paused=0')

    def start(self, rid, actor):
        self.ledger.start(rid, 'ask', Subject(actor, ('administrator',), ('standard',)),
                          'c'*64, (self.plan,), activation='a'*64, project='proj_fixture')

    def settle(self, rid, actor):
        subject = Subject(actor, ('administrator',), ('standard',))
        self.ledger.claim(rid, 0, subject, 'c'*64, self.bound, project='proj_fixture')
        self.assertTrue(self.ledger.settle_stage(rid, 0, self.bound.binding, 'resp_fixture_'+rid, Units(2, 2)))
        self.assertEqual(self.ledger.finish(rid),'closed')

    def test_two_administrators_share_the_limit_and_duplicate_ids_stay_reserved(self):
        self.set_limit(1)
        gate = Barrier(2)
        def reserve(actor):
            rid = f'{actor:032x}'
            gate.wait(5)
            try:
                self.start(rid, actor)
                return actor, rid, 'reserved'
            except Refused as error:
                return actor, rid, error.reason
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(reserve, (1, 2)))
        self.assertEqual({result[2] for result in results}, {'reserved','outstanding_live_request'})
        actor, rid, _ = next(result for result in results if result[2]=='reserved')
        with self.assertRaisesRegex(Refused,'duplicate_request'):
            self.start(rid, 3-actor)
        self.settle(rid, actor)
        with self.assertRaisesRegex(Refused,'site_daily_limit'):
            self.start('d'*32, 3-actor)
        with self.ledger._transaction(read_only=True) as db:
            self.assertEqual(tuple(db.execute('SELECT account,day FROM embedding_operation').fetchone()),
                             (actor,'2026-12-15'))
            self.assertEqual(self.ledger.daily_queries(db,'2026-12-15'),1)
        self.now = datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)
        self.start('e'*32, 3-actor)
        self.settle('e'*32, 3-actor)

    def test_unlimited_keeps_limits_and_outstanding_requests_across_midnight(self):
        self.set_limit(None)
        self.start('1'*32, 1)
        self.now = datetime(2026, 12, 16, 5, 0, 1, tzinfo=timezone.utc)
        with self.assertRaisesRegex(Refused,'outstanding_live_request'):
            self.start('2'*32, 2)
        self.assertEqual(self.ledger.finish('1'*32),'free')
        for char, actor in [('2',2),('3',1),('4',2)]:
            self.start(char*32, actor)
            self.settle(char*32, actor)
        with self.ledger._transaction(read_only=True) as db:
            _, limits, _, day, month=self.ledger._state(db, read_only=True)
            self.assertEqual(limits.dollars_micro,10000)
            self.assertEqual(self.ledger.daily_queries(db,day),3)
            self.assertEqual(self.ledger.daily_queries(db,'2026-12-15'),0)
            self.assertEqual(self.ledger._budget(db,month)['settled_tokens'],12)

    def test_conversion_requires_review_and_archives_the_previous_policy(self):
        from quota_admin import EMPTY
        from json import loads
        with self.assertRaisesRegex(Refused,'query_policy_review_required'):
            self.ledger.save_daily_query_limit(self.admin,'a'*32,1,None,reviewed=False)
        result = self.ledger.save_daily_query_limit(self.admin,'a'*32,1,None,reviewed=True)
        self.assertEqual(result['revision'],2)
        duplicate = self.ledger.save_daily_query_limit(self.admin,'a'*32,1,None,reviewed=True)
        self.assertEqual(duplicate['status'],'already_saved')
        with self.ledger._transaction(read_only=True) as db:
            self.assertEqual(self.ledger._policy(db)[1],{'daily_query_limit':None})
            audit=loads(db.execute('SELECT proposed FROM quota_policy_audit').fetchone()[0])
            self.assertEqual(audit['prior'],EMPTY)
