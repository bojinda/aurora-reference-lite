"""Exercise paid admission and the actual private host recovery command."""
from json import loads
from shutil import copytree
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from embedding_ledger import EmbeddingLedger, INDEX_LIMIT, Stage
from openai_embeddings import EmbeddingConfig
from backend_python import __file__ as backend_launcher
from quota_admin import Administrator, Subject
from usage_ledger import Limits, Rates, Refused, Units

PROJECT = 'proj_fixture'
ACTOR = Administrator(7, True)
SUBJECT = Subject(7, ('administrator',), ('standard',))
RATES = EmbeddingConfig('text-embedding-3-small', 'a' * 64, project=PROJECT).rates
STAGE = Stage(RATES, Units(100, 0), 'b' * 64)
RELEASE = Path(sys.executable).parents[2]
INSTALLED = (RELEASE / 'release.json').is_file()
LAUNCHER = RELEASE / 'knowledge/backend_python.py' if INSTALLED else Path(backend_launcher)


class ReleaseCorrections(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        (self.state / 'owner.lock').touch(mode=0o600)
        self.ledger = EmbeddingLedger.create_initial(self.state / 'live.sqlite', 'UTC')
        self.ledger.allow_paused_maintenance = True
        with self.ledger._transaction() as db:
            db.execute('UPDATE control SET limits=?', (Limits(1000, 10000, 0, None, None).encode(),))
            self.ledger._advance_fresh_baseline(db)
        self.ledger.save_daily_query_limit(ACTOR, 'e' * 32, 1, None, reviewed=True)

    def funding(self, approved):
        with self.ledger._transaction() as db:
            row, _, utc, _, _ = self.ledger._state(db)
            self.ledger.save_provider_funding(db, row, actor=ACTOR.account, utc=utc,
                                              connections=['openai-default'] if approved else [],
                                              project=PROJECT if approved else None)

    def start(self, rid, project=PROJECT):
        self.ledger.start(rid, 'index', SUBJECT, 'c' * 64, (STAGE,), index_month_cap=1000, project=project)

    def claim(self, rid, project=PROJECT):
        self.ledger.claim(rid, 0, SUBJECT, 'c' * 64, STAGE, document_index=True, project=project)

    def test_paid_admission_and_claim_require_exact_approved_project(self):
        rid = '1' * 32
        ask = Stage(Rates('fictional', 1_000_000, 1_000_000, 0), Units(10, 10), None, 'answer')
        with self.assertRaisesRegex(Refused, 'funding_openai_not_authorized'):
            self.start(rid)
        for kind, stages in (('diagnostic', (STAGE,)), ('ask', (ask,))):
            with self.assertRaisesRegex(Refused, 'funding_openai_not_authorized'):
                self.ledger.start(rid, kind, SUBJECT, 'c' * 64, stages, project=PROJECT)
        for approved in (True, False):
            self.funding(approved)
            with self.assertRaisesRegex(Refused, 'funding_openai_project_changed' if approved
                                        else 'funding_openai_not_authorized'):
                self.start(rid, 'proj_other')
        self.funding(True)
        self.start(rid)
        with self.assertRaisesRegex(Refused, 'funding_openai_project_changed'):
            self.claim(rid, 'proj_other')
        self.claim(rid)
        self.ledger.cancel_untransmitted_stage(rid, 0, STAGE.binding)
        self.ledger.finish(rid)
        self.funding(False)
        with self.assertRaisesRegex(Refused, 'funding_openai_not_authorized'):
            self.start('2' * 32)

    def command(self, *args):
        arguments = [str(self.state), '--actor', str(ACTOR.account), *args]
        if INSTALLED:
            return [sys.executable, '-I', '-S', '-B', str(LAUNCHER), 'entry', 'usage-recovery', *arguments]
        # Source-tree tests exercise adjudication without simulating a matched
        # install. The packaged run always uses the supported checked launcher.
        return [sys.executable, '-B', '-c',
                'import sys; from profile_runtime import usage_recovery; usage_recovery(sys.argv[1:])', *arguments]

    def cli(self, *args, error=None):
        run = subprocess.run(self.command(*args), text=True, capture_output=True, timeout=15)
        if error is not None:
            self.assertEqual(run.returncode, 1)
            self.assertIn(error, run.stderr)
            return
        self.assertEqual(run.returncode, 0, run.stderr)
        return loads(run.stdout)

    def test_packaged_adjudication_and_restart_preserve_audit_and_fault(self):
        self.funding(True)
        for digit, decision, extra in (
            ('1', 'confirmed', ('--receipt', 'fixture-usage', '--input-tokens', '100', '--output-tokens', '0')),
            ('2', 'estimated', ()),
            ('3', 'no-charge', ()),
        ):
            rid = digit * 32
            self.start(rid)
            self.claim(rid)
            self.cli('list', error='recovery_required')
            self.ledger.recover_interrupted()
            with self.ledger._transaction() as db:
                budget = self.ledger._budget(db, self.ledger._state(db)[-1])
                self.assertEqual(budget['uncertain_tokens'], 100)
                if decision == 'no-charge':
                    db.execute("UPDATE control SET fault='provider_overrun'")
            before = self.cli('list')
            self.assertEqual(before['held'][0]['operation'], rid)
            arguments = ('resolve', rid, '0', decision, '--reference', 'Fictional operator reference', *extra)
            outcome = self.cli(*arguments)
            self.assertTrue(outcome['paused'])
            self.assertEqual(outcome['tokens'], 0 if decision == 'no-charge' else 100)
            self.assertEqual(outcome['fault'], 'provider_overrun' if decision == 'no-charge' else '')
            self.cli(*arguments, error='operation_stage_already_reconciled')
            after = self.cli('list')
            self.assertEqual(after['held'], [])
            self.assertEqual(len(after['decisions']), int(digit))
            self.assertEqual({item['actor'] for item in after['decisions']}, {ACTOR.account})


    def test_maximum_stage_count_recovers_an_interrupted_late_claim(self):
        self.funding(True)
        rid = '4' * 32
        stage = Stage(RATES, Units(15, 0), 'b' * 64)
        def start(size):
            self.ledger.start(rid, 'index', SUBJECT, 'c' * 64, (stage,) * size,
                              index_month_cap=1000, project=PROJECT)
        with self.assertRaisesRegex(ValueError, 'embedding_batch_limit'):
            start(INDEX_LIMIT + 1)
        start(INDEX_LIMIT)
        uncertain = INDEX_LIMIT - 2
        for ordinal in range(uncertain + 1):
            self.ledger.claim(rid, ordinal, SUBJECT, 'c' * 64, stage, document_index=True, project=PROJECT)
            if ordinal < uncertain:
                self.assertTrue(self.ledger.settle_stage(rid, ordinal, stage.binding,
                                                         f'resp_large_{ordinal}', stage.limits))
        self.cli('list', error='recovery_required')
        recovery = self.ledger.recover_interrupted()
        self.assertEqual(recovery['staged_cancelled_stages'], 1)
        self.assertEqual(recovery['staged_uncertain_stages'], 1)
        self.assertEqual(self.cli('list')['held'][0]['stage'], uncertain)
        self.cli('resolve', rid, str(uncertain), 'no-charge', '--reference', 'Fictional no-charge confirmation')
        with self.ledger._transaction() as db:
            self.ledger._verify_binding_inventory(db)
            self.assertEqual(tuple(db.execute("SELECT count(*), sum(actual_tokens) FROM embedding_stage "
                                              "WHERE status='settled'").fetchone()), (uncertain, 15 * uncertain))
        self.assertEqual(self.cli('list')['held'], [])

    def test_obsolete_direct_command_refuses_recovery(self):
        path = LAUNCHER.with_name('profile_runtime.py')
        before = self.ledger.path.read_bytes()
        run = subprocess.run(
            [sys.executable, '-EB', str(path), 'usage-recovery', str(self.state),
             '--actor', str(ACTOR.account), 'list'],
            text=True, capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 1)
        self.assertIn('backend_python.py entry usage-recovery', run.stderr)
        self.assertEqual(run.stdout, '')
        self.assertEqual(self.ledger.path.read_bytes(), before)

    @unittest.skipUnless(INSTALLED, 'requires a matched installed backend from the ZIP')
    def test_checked_operator_refuses_missing_and_invalid_dependencies(self):
        # Damage only a private disposable copy of the installed release.
        copy = Path(self.enterContext(TemporaryDirectory())) / RELEASE.name
        copytree(RELEASE, copy, symlinks=True)
        venv = copy / 'venv'
        command = [str(venv / 'bin/python'), '-I', '-S', '-B',
                   str(copy / 'knowledge/backend_python.py'), 'entry', 'usage-recovery',
                   str(self.state), '--actor', str(ACTOR.account), 'list']
        installed = venv / 'lib' / f'python{sys.version_info.major}.{sys.version_info.minor}' / 'site-packages'
        healthy = subprocess.run(command, text=True, capture_output=True, timeout=15)
        self.assertEqual(healthy.returncode, 0, healthy.stderr)
        self.assertTrue(loads(healthy.stdout)['paused'])
        before = self.ledger.path.read_bytes()

        metadata = next(installed.glob('tiktoken-*.dist-info/METADATA'))
        original_metadata = metadata.read_bytes()
        module = installed / 'pypdf/__init__.py'
        original_module = module.read_bytes()
        for kind, path, original in (('missing', metadata, original_metadata),
                                     ('invalid', module, original_module)):
            with self.subTest(dependency=kind):
                if kind == 'missing':
                    path.unlink()
                else:
                    path.write_text("raise RuntimeError('invalid dependency imported')\n")
                try:
                    refused = subprocess.run(command, text=True, capture_output=True, timeout=15)
                    self.assertEqual(refused.returncode, 1)
                    self.assertIn('dependencies_mismatch', refused.stderr)
                    self.assertNotIn('invalid dependency imported', refused.stderr)
                    self.assertEqual(refused.stdout, '')
                    self.assertEqual(self.ledger.path.read_bytes(), before)
                finally:
                    path.write_bytes(original)
        unchecked = subprocess.run([command[0], '-E', '-B', *command[4:]],
                                   text=True, capture_output=True, timeout=15)
        self.assertEqual(unchecked.returncode, 1)
        self.assertIn('environment_mismatch', unchecked.stderr)
        self.assertEqual(unchecked.stdout, '')
        self.assertEqual(self.ledger.path.read_bytes(), before)

    def test_retained_direct_answer_receipt_at_ordinal_minus_one(self):
        from dataclasses import asdict
        from hashlib import sha256

        from answer_policy import AnswerPolicy
        from execution_profile import CountBinding, ProfilePlan, core_digest
        from model_catalogue import preset_records
        from openai_adapter import Profile
        from profile_research import CONTRACT
        from usage_ledger import canonical

        policy = AnswerPolicy(1, 'Fictional workshop', '')
        record = next(r for r in preset_records() if r['model'] == 'gpt-6-luna')
        profile = Profile(**{key: record[key] for key in (
            'model', 'rate_version', 'input_per_million', 'output_per_million',
            'max_input_tokens', 'max_output_tokens')}, reasoning_effort='medium')
        plan = ProfilePlan('standard', 1, record['id'], record['connection'], record['contract'], 'a' * 64,
                           1, core_digest(), policy.revision,
                           sha256(policy.developer_instructions().encode()).hexdigest(), profile, policy)
        with self.ledger._transaction() as db:
            db.execute('UPDATE control SET limits=?', (Limits(10000, 20000, 0, None, None).encode(),))
            self.ledger._advance_fresh_baseline(db)
        self.funding(True)
        self.ledger.enable(ACTOR, plan, project=PROJECT)

        # Seed the persisted shape of a historical direct answer whose
        # provider receipt arrived without confirmed usage.
        rid = '6' * 32
        receipt = 'resp_fictional_direct_answer'
        bound = Units(100, profile.max_output_tokens)
        actual = Units(100, 12)
        binding = CountBinding(rid, plan.identity, 'b' * 64, 'c' * 64, 'd' * 64, 'e' * 64)
        authority = 'f' * 64
        profile_digest = sha256(canonical(asdict(profile)).encode()).hexdigest()
        with self.ledger._transaction() as db:
            row, _, utc, day, month = self.ledger._state(db)
            db.execute("""INSERT INTO requests(request_id,account,mode,admitted_utc,day,month,
                config_revision,rates,bound,max_cost,max_tokens,status,dispatched_utc)
                VALUES(?,?,'standard',?,?,?,?,?,?,?,?,'uncertain',?)""",
                       (rid, ACTOR.account, utc, day, month, row['revision'], canonical(asdict(profile.rates)),
                        canonical(asdict(bound)), profile.rates.cost(bound), bound.tokens, utc))
            db.execute('INSERT INTO live_binding VALUES(?,?,?,?,?,?,?,?)',
                       (rid, binding.request_sha256, binding.count_sha256, profile_digest, authority,
                        profile.model, bound.input_tokens, receipt))
            db.execute('INSERT INTO live_research_request VALUES(?,?,?)',
                       (rid, plan.identity, canonical({'contract': CONTRACT, 'account': ACTOR.account,
                                                       'authority_digest': authority, 'count_binding': asdict(binding)})))
            self.ledger._latch(db, 'uncertain_dispatch')

        listing = self.cli('list')
        self.assertEqual(listing['held'], [{
            'operation': rid, 'stage': -1, 'kind': 'answer', 'provider_operation': 'generation',
            'token_cap': bound.tokens, 'cost_cap': profile.rates.cost(bound), 'receipt': receipt,
        }])
        args = ('resolve', rid, '-1', 'confirmed', '--reference', 'Fictional direct answer evidence',
                '--input-tokens', '100', '--output-tokens', '12', '--receipt')
        self.cli(*args, 'resp_wrong', error='invalid_provider_receipt')
        outcome = self.cli(*args, receipt)
        self.assertEqual((outcome['stage'], outcome['tokens'], outcome['micro_usd'],
                          outcome['paused'], outcome['fault']),
                         (-1, actual.tokens, profile.rates.cost(actual), True, ''))
        self.cli(*args, receipt, error='operation_stage_already_reconciled')
        after = self.cli('list')
        self.assertEqual(after['held'], [])
        self.assertTrue(after['paused'])
        audit, = after['decisions']
        self.assertEqual((audit['operation'], audit['stage'], audit['actor'], audit['decision'],
                          audit['original_fault']), (rid, -1, ACTOR.account, 'confirmed', 'uncertain_dispatch'))
        with self.ledger._transaction(read_only=True) as db:
            recorded = db.execute("""SELECT status,actual_cost,actual_tokens,response_id FROM requests
                JOIN live_binding USING(request_id) WHERE request_id=?""", (rid,)).fetchone()
            self.assertEqual(tuple(recorded), ('settled', profile.rates.cost(actual), actual.tokens, receipt))


class MigrationQueryCarry(unittest.TestCase):
    def test_equivalent_orders_and_legacy_decision(self):
        from datetime import datetime, timezone
        from shutil import copyfile
        from site_migration import (MIGRATION_RECONCILIATION, archived_query_policy, baseline_digest,
                                    reconciliation_review, reconcile_migration)
        from quota_admin import EMPTY
        from usage_ledger import canonical

        root = Path(self.enterContext(TemporaryDirectory()))
        manifest = 'a' * 64
        for number, (kind, source_zone, order, expected) in enumerate((
            ('shared', 'America/Toronto', 'financial-first', 1),
            ('shared', 'America/Toronto', 'policy-first', 1),
            ('shared', 'America/Toronto', 'older-decision', 1),
            ('independent', 'UTC', 'financial-first', 2),
            ('independent', 'UTC', 'policy-first', 2),
        )):
            with self.subTest(kind=kind, source_zone=source_zone, order=order):
                target = root / str(number)
                data = target / 'data'
                provider = data / 'provider'
                archive = target / ('migration-history-' + manifest)
                parked = target / ('migration-empty-' + manifest) / 'provider'
                for folder in (provider, archive, parked):
                    folder.mkdir(parents=True, mode=0o700)
                parked.parent.chmod(0o700)
                (data / 'manifest.sha256').write_text(manifest)
                history = EmbeddingLedger.create_initial(archive / 'ledger.sqlite', source_zone)
                history.clock = lambda: datetime(2026, 12, 9, tzinfo=timezone.utc)
                history.admin_save_policy(ACTOR, 'c' * 32, 1, EMPTY)
                rates = Rates('fictional', 1_000_000, 1_000_000, 0)
                plan = Stage(rates, Units(10, 10), None, 'answer')
                bound = Stage(rates, Units(10, 10), 'b' * 64, 'answer')
                history.save_daily_query_limit(ACTOR, 'd' * 32, 1, None, reviewed=True)
                with history._transaction() as db:
                    row, _, utc, _, _ = history._state(db, read_only=True)
                    history.save_provider_funding(db, row, actor=ACTOR.account, utc=utc,
                                                  connections=['openai-default'], project=PROJECT)
                    db.execute('UPDATE control SET limits=?,paused=0',
                               (Limits(1000, 1000, 0, rates, None).encode(),))
                    history._advance_fresh_baseline(db)
                    db.execute("INSERT INTO embedding_activation VALUES(1,?,?)", ('a' * 64, ACTOR.account))
                for key, instant in (
                    ('1', datetime(2026, 12, 9, 14, tzinfo=timezone.utc)),
                    ('2', datetime(2026, 12, 10, 14, tzinfo=timezone.utc)),
                    ('3', datetime(2026, 12, 11, 0, 30, tzinfo=timezone.utc)),
                ):
                    if key == '3' and source_zone == 'America/Toronto':
                        continue
                    history.clock = lambda: instant
                    rid = key * 32
                    history.start(rid, 'ask', SUBJECT, 'c' * 64, (plan,), activation='a' * 64, project=PROJECT)
                    history.claim(rid, 0, SUBJECT, 'c' * 64, bound, project=PROJECT)
                    history.settle_stage(rid, 0, bound.binding, 'resp_fixture' + key, Units(2, 2))
                    history.finish(rid)
                history.pause_managed()
                dest = EmbeddingLedger.create_initial(provider / 'live.sqlite', 'America/Toronto')
                dest.clock = lambda: datetime(2026, 12, 11, 1, tzinfo=timezone.utc)
                copyfile(dest.path, parked / 'live.sqlite').chmod(0o600)
                with dest._transaction() as db:
                    dest._latch(db, MIGRATION_RECONCILIATION)
                request = dict(manifest=manifest, actor=ACTOR.account, historical_ledger=baseline_digest(history),
                               destination_ledger=baseline_digest(EmbeddingLedger(parked / 'live.sqlite')),
                               allocation_kind=kind, project=PROJECT, other_cost=7, other_tokens=3,
                               allocation=100, total_tokens=100, quota_scope='separate')
                archived = archived_query_policy(target)

                def convert():
                    with self.assertRaisesRegex(Refused, 'query_policy_review_required'):
                        dest.save_daily_query_limit(ACTOR, 'e' * 32, 1, expected, reviewed=False, archived=archived)
                    dest.save_daily_query_limit(ACTOR, 'e' * 32, 1, expected, reviewed=True, archived=archived)

                if order == 'policy-first':
                    convert()
                with dest._transaction(read_only=True) as db:
                    review = reconciliation_review(data, dest, db, request)
                self.assertEqual(review['history']['daily_queries'], expected)
                request['review'] = review['review']
                reconcile_migration(data, dest, request)
                reconcile_migration(data, dest, request)
                if order == 'older-decision':
                    with dest._transaction() as db:
                        decision = dest.migration_allocation(db)
                        for field in ('query_day', 'query_day_basis', 'carried_daily_queries'):
                            del decision[field]
                        db.execute('UPDATE migration_allocation_audit SET decision=?', (canonical(decision),))
                if order != 'policy-first':
                    convert()
                original = dest.path.read_bytes()
                restored = EmbeddingLedger(dest.path, clock=dest.clock)
                with restored._transaction(read_only=True) as db:
                    _, limits, _, day, month = restored._state(db, read_only=True)
                    self.assertEqual(restored.daily_queries(db, day), expected)
                    with self.assertRaisesRegex(Refused, 'site_daily_limit'):
                        restored._question_check(db, SUBJECT, day, month, 1)
                    self.assertEqual(restored.daily_queries(db, '2026-12-11'), 0)
                    self.assertEqual((limits.dollars_micro, limits.tokens), (85, 89) if kind == 'shared' else (93, 97))
                self.assertEqual(restored.path.read_bytes(), original)
                if order == 'policy-first' and kind == 'shared':
                    self.check_repeat_transfer(target, data, request, dest.clock, expected)

    def check_repeat_transfer(self, target, data, request, clock, expected):
        from hashlib import sha256
        from migration_bundle import install_files, seal_bundle
        from site_migration import baseline_digest, reconciliation_review, reconcile_migration

        destination = target / 'repeat' / 'data'
        for workspace in (data, destination):
            for relative in ('documents/jobs', 'indexes', 'tmp', 'provider'):
                inside = workspace / relative
                inside.mkdir(parents=True, exist_ok=True, mode=0o700)
                inside.chmod(0o700)
                if relative == 'documents/jobs':
                    inside.parent.chmod(0o700)
            workspace.chmod(0o700)
            workspace.parent.chmod(0o700)
            (workspace / 'provider/owner.lock').touch(mode=0o600)
        snapshot = target / 'wordpress.jsonl'
        snapshot.touch(mode=0o600)
        bundle = target / 'repeat-bundle'
        manifest = seal_bundle(data, bundle, snapshot)
        digest = sha256((bundle / 'manifest.json').read_bytes()).hexdigest()
        ledger = EmbeddingLedger.create_initial(destination / 'provider/live.sqlite', 'America/Toronto')
        ledger.clock = clock
        baseline = baseline_digest(ledger)
        install_files(destination, bundle, digest, baseline=baseline, plan=digest + ':' + 'f' * 64)
        request = dict(request, manifest=digest, historical_ledger=manifest['files']['ledger.sqlite'][1],
                       destination_ledger=baseline, other_cost=0, other_tokens=0)
        with ledger._transaction(read_only=True) as db:
            review = reconciliation_review(destination, ledger, db, request)
        self.assertEqual(review['history']['daily_queries'], expected)
        reconcile_migration(destination, ledger, dict(request, review=review['review']))
        with ledger._transaction(read_only=True) as db:
            _, _, _, day, _ = ledger._state(db, read_only=True)
            self.assertEqual(ledger.daily_queries(db, day), expected)
