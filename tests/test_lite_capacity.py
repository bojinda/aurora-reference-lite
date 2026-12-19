"""Offline qualification of the existing catalogue, index builder and ledger."""
from itertools import count
from pathlib import Path
import struct
from types import SimpleNamespace
from unittest.mock import patch

import document_intake as intake
import document_jobs as jobs
from embedding_execution import EmbeddingOwner, Permission, index_binding
from embedding_index import Build
from embedding_index_jobs import request, run, status
from embedding_index import PASSAGE_LIMIT, Publication, Store, check_full_build
from embedding_ledger import EmbeddingLedger, INDEX_LIMIT
from openai_adapter import AdapterError
from openai_embeddings import (EmbeddingConfig, INDEX_TOKEN_LIMIT, MAX_ITEMS, MAX_TOKENS, Review)
from lite_capacity_workload import passages
from quota_admin import Administrator, Subject
from test_m4_document_jobs import Fixture, publication
from usage_ledger import Limits, Refused

TOKENIZER = Path(jobs.__file__).resolve().parents[1] / 'cl100k_base.tiktoken'
CONFIG = EmbeddingConfig('text-embedding-3-small', 'a'*64, project='proj_fixture')


class CapacityTests(Fixture):
    workspace_name = 'documents'

    def setUp(self):
        super().setUp()
        self.store = Store(intake.private_dir(self.workspace.parent/'indexes', create=True))

    def draft(self, number, size, kind=None, density=4):
        ident = f'{number:032x}'
        content = ''.join(passages(number, size, kind, density) if kind else
                          (f'Manual {number} item {line} is ready.\n' for line in range(size)))
        self.upload(self.meta('.txt', id=ident), content.encode())
        if size > 1:
            working, source, raw, _, _, reviewed, _ = self.q._draft(ident)
            # Prepare the fixture with the same split routine as the review UI.
            extraction = intake.Extraction(raw, source['pages'])
            spans = [dict(locator='document', lines=[1,size], references=[], group='review-group-0',
                          label=None, chars=[0,len(content)])]
            for i in range(1,size):
                jobs.edit_span(spans, i-1, dict(op='split', locator='', after=i), extraction)
            jobs.save_status(working, dict(source, span_format=1, flagged_pages=[]), filename='source.json')
            jobs.save_status(working, dict(reviewed, passages=spans), filename='review.json')
        return ident

    def build(self, previous=None):
        return Build(self.q, self.store, CONFIG, TOKENIZER, previous=previous)

    def funded_ledger(self, tokens=None):
        provider = intake.private_dir(self.workspace.parent/'provider', create=True)
        (provider/'owner.lock').touch(mode=0o600)
        ledger = EmbeddingLedger.create_initial(provider/'live.sqlite', 'UTC')
        actor = Administrator(1, True)
        with ledger._transaction() as db:
            row, _, utc, _, month = ledger._state(db)
            ledger.save_spending_limits(db, row, Limits(100000, tokens, 0, None, None),
                                        actor=1, utc=utc, month=month)
        with ledger._transaction() as db:
            row, _, utc, _, _ = ledger._state(db)
            ledger.save_provider_funding(db, row, actor=actor.account, utc=utc,
                                         connections=['openai-default'], project=CONFIG.project)
        return provider, ledger

    def build_offline(self, work):
        provider, ledger = self.funded_ledger()
        with ledger._transaction() as db:
            row, _, _, _, month = ledger._state(db)
            reviewed_period = (row['revision'], month)
        sequence = count()
        vector = struct.pack('<f', 1.0) * CONFIG.dimensions

        def prepare(request):
            return lambda sent: Review(f'resp_fixture_{next(sequence)}', sent.tokens,
                                       (vector,) * len(sent.inputs), 'ok')

        rid, cap = '2'*32, 100000
        permission = Permission(Subject(1, ('administrator',), ('standard',)), '1'*64,
                                index_binding(rid,work,cap), work.publication.collections)
        with EmbeddingOwner(provider, managed=True) as owner, \
             patch('embedding_execution.credential_revision', return_value=CONFIG.credential_revision):
            owner._ledger.allow_paused_maintenance = True
            with self.assertRaisesRegex(Refused, 'indexing_budget'):
                blank = Permission(permission.subject, '1'*64, index_binding(rid,work,1), permission.index_collections)
                owner.build_index(rid,blank,work,lambda *_:blank,index_month_cap=1,prepare_transport=prepare)
            result = owner.build_index(rid,permission,work,lambda *_:permission,index_month_cap=cap,
                                       prepare_transport=prepare,reviewed_period=reviewed_period)
        self.assertEqual(result.status, 'settled', result)
        with ledger._transaction() as db:
            ledger._verify_binding_inventory(db)
            self.assertEqual(tuple(db.execute('SELECT count(*), max(ordinal), sum(actual_tokens) '
                "FROM embedding_stage WHERE status='settled'").fetchone()),
                (len(work.work), len(work.work)-1, sum(r.tokens for _, r in work.work)))
        self.assertEqual(len(self.store.read(work.publication, CONFIG).vectors), len(work.rows))

    def test_full_library_has_room_for_multiple_documents_and_survives_deletion(self):
        for number, size in enumerate((1000, 1000, 1000, 1000, 96), 1):
            ident = self.draft(number, size)
            current = self.q.publish(ident, publication(self.q,ident))['snapshot']
        work = self.build()
        self.assertEqual(len(work.rows), PASSAGE_LIMIT)
        self.assertEqual(len(work.work), 128)
        self.build_offline(work)
        extra = self.draft(6, 1)
        with self.assertRaisesRegex(jobs.CorrectionRefused, 'embedding_corpus_limit'):
            self.q.publish(extra, publication(self.q,extra))
        self.assertEqual(Publication.current(self.q)[0].snapshot, current)
        self.assertEqual(self.q.status(extra)['state'], 'draft')
        # Simulate a previously valid catalogue that published one document too
        # many on 0.9.26. Its existing predecessor index remains readable.
        with patch('embedding_index.check_full_build'):
            historical = self.q.publish(extra, publication(self.q,extra))['snapshot']
        retained, _ = Publication.retained(self.q, current)
        self.assertEqual(len(self.store.read(retained, CONFIG).vectors), PASSAGE_LIMIT)
        self.assertEqual(self.q._publications()[-1], historical)
        with self.assertRaisesRegex(AdapterError, 'embedding_corpus_limit'):
            self.build()
        removal = dict(collection='example', snapshot=historical, confirm=True)
        self.q.remove_published(extra, dict(removal, finish=False))
        self.q.remove_published(extra, dict(removal, finish=True))
        surviving = self.build()
        self.assertEqual(len(surviving.rows), PASSAGE_LIMIT)
        self.assertEqual(len(surviving.work), 128)
        self.assertFalse(surviving.cache)

    def test_deletion_can_rebuild_1200_survivors_without_earlier_vectors(self):
        for number, size in enumerate((600, 600, 1), 1):
            ident = self.draft(number, size)
            current = self.q.publish(ident, publication(self.q,ident))['snapshot']
        removal = dict(collection='example', snapshot=current, confirm=True)
        self.q.remove_published(ident, dict(removal, finish=False))
        self.q.remove_published(ident, dict(removal, finish=True))
        work = self.build()
        self.assertEqual((len(work.rows), len(work.work), work.cache), (1200, 38, {}))
        self.build_offline(work)

    def test_previous_vectors_are_reused_in_multi_document_library(self):
        first = self.draft(1, 10)
        previous = self.q.publish(first, publication(self.q,first))['snapshot']
        first_work = self.build()
        vector = struct.pack('<f', 1.0) * CONFIG.dimensions
        first_work.accept(first_work.work[0][0], Review('1'*64, first_work.work[0][1].tokens,
                                                      (vector,) * 10, 'ok'))
        first_work.install()
        next_id = self.draft(2, 10)
        self.q.publish(next_id, publication(self.q,next_id))
        work = self.build(previous)
        self.assertEqual(len(work.cache), 10)
        self.assertEqual(sum(len(request.inputs) for _, request in work.work), 10)

    def test_token_limit_stops_planning_before_later_passages(self):
        def catalogue(lengths):
            return SimpleNamespace(passages={f'{i:04d}':SimpleNamespace(excerpt_hash=str(i), excerpt=str(v))
                                             for i,v in enumerate(lengths)})
        # Use the production batching and request validators with exactly
        # controlled token counts for the aggregate and individual boundaries.
        with patch('embedding_index.load_tokenizer'), patch('embedding_index.tokenize',
                side_effect=lambda tokenizer, text: (42,) * int(text)) as encode:
            inputs = [5000] * (INDEX_TOKEN_LIMIT // 5000)
            check_full_build(catalogue(inputs), TOKENIZER)
            encode.reset_mock()
            with self.assertRaisesRegex(AdapterError, 'embedding_index_token_limit'):
                check_full_build(catalogue(inputs + [1,1]), TOKENIZER)
            self.assertEqual(encode.call_count, len(inputs) + 1)
            with self.assertRaisesRegex(AdapterError, 'embedding_input_limit'):
                check_full_build(catalogue([MAX_TOKENS + 1]), TOKENIZER)
        self.assertEqual(INDEX_TOKEN_LIMIT, 1_000_000)
        self.assertEqual(INDEX_LIMIT, PASSAGE_LIMIT // MAX_ITEMS + 2 * INDEX_TOKEN_LIMIT // (MAX_TOKENS + 1) + 1)

    def test_realistic_agreements_and_manual_reuse_and_full_rebuild(self):
        vector = struct.pack('<f', 1.0) * CONFIG.dimensions
        for number in range(1, 5):
            ident = self.draft(number, 894, 'Agreement')
            previous = self.q.publish(ident, publication(self.q,ident))['snapshot']
            work = self.build()
            self.assertEqual(sum(r.tokens for _,r in work.work), 145898 * number)
            self.assertEqual(len(work.work), 28 * number)
        for keys, batch in work.work:
            work.accept(keys, Review('fixture', batch.tokens, (vector,) * len(keys), 'ok'))
        work.install()
        manual = self.draft(5, 520, 'Maintenance', 7)
        current = self.q.publish(manual, publication(self.q,manual))['snapshot']
        mixed = self.build()
        self.assertEqual((len(mixed.rows), sum(r.tokens for _,r in mixed.work)), (4096, 717987))
        self.assertGreaterEqual(len(mixed.work), 128)
        reuse = self.build(previous)
        self.assertEqual(len(reuse.cache), 3576)
        self.assertEqual(sum(r.tokens for _,r in reuse.work), 134395)
        removal = dict(collection='example', snapshot=current, confirm=True)
        self.q.remove_published(manual, dict(removal, finish=False))
        self.q.remove_published(manual, dict(removal, finish=True))
        self.assertEqual(list(self.store.directory.iterdir()), [])
        surviving = self.build()
        self.assertEqual((len(surviving.rows), sum(r.tokens for _,r in surviving.work)), (3576, 583592))
        self.build_offline(surviving)

    def test_approved_worker_builds_dense_4096_passages_near_token_ceiling(self):
        for number, density in enumerate((7,7,6,6), 1):
            ident = self.draft(number, 894, 'Maintenance', density)
            earlier = self.q.publish(ident, publication(self.q,ident))['snapshot']
        too_much = self.draft(6, 520, 'Maintenance', 8)
        with self.assertRaisesRegex(jobs.CorrectionRefused, 'embedding_index_token_limit'):
            self.q.publish(too_much, publication(self.q,too_much))
        self.assertEqual(Publication.current(self.q)[0].snapshot, earlier)
        self.assertEqual(self.q.status(too_much)['state'], 'draft')
        ident = self.draft(5, 520, 'Maintenance', 7)
        self.q.publish(ident, publication(self.q,ident))
        planned_batches = len(self.build().work)
        _, ledger = self.funded_ledger(tokens=997398)
        sequence = count()
        vector = struct.pack('<f', 1.0) * CONFIG.dimensions

        def prepare(owner, _batch):
            # Independent buffers mirror decoded provider vectors in memory.
            return lambda sent: Review(f'resp_dense_{next(sequence)}', sent.tokens,
                                       tuple(bytes(bytearray(vector)) for _ in sent.inputs), 'ok')

        meta = dict(model=CONFIG.model, project=CONFIG.project, actor=1, collections=['example'])
        with patch('embedding_index_jobs.credential_revision', return_value=CONFIG.credential_revision), \
             patch('embedding_execution.credential_revision', return_value=CONFIG.credential_revision), \
             patch('managed_provider.require_embedding_model'), patch.object(EmbeddingOwner,'prepare_embedding',prepare):
            estimate = request(self.q, 'GET', meta)
            self.assertEqual((estimate['state'], estimate['input_tokens']), ('blocked', 997399))
            with ledger._transaction() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM embedding_operation').fetchone()[0], 0)
                row, _, utc, _, month = ledger._state(db)
                ledger.save_spending_limits(db, row, Limits(100000, 997399, 0, None, None),
                                            actor=1, utc=utc, month=month)
            estimate = request(self.q, 'GET', meta)
            self.assertEqual((estimate['state'], estimate['passages'], estimate['input_tokens']),
                             ('available', 4096, 997399))
            approval = dict(meta, review=estimate['review'])
            self.assertEqual(request(self.q, 'POST', approval)['reason'], 'embedding_index_scope_denied')
            self.assertEqual(status(self.q), {})
            self.assertEqual(request(self.q, 'POST', dict(approval, confirm_paid=True))['state'], 'queued')
            self.assertTrue(run(self.q))
        self.assertEqual(status(self.q)['state'], 'ready', status(self.q))
        installed, _ = Publication.current(self.q)
        self.assertEqual(len(self.store.read(installed, CONFIG).vectors), 4096)
        with ledger._transaction() as db:
            ledger._verify_binding_inventory(db)
            self.assertEqual(tuple(db.execute('SELECT count(*), sum(actual_tokens), sum(actual_cost) '
                "FROM embedding_stage WHERE status='settled'").fetchone()),
                (planned_batches, 997399, estimate['cost']))
