"""Focused publication, edition and accounting regressions on fictional workspaces."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch
import shutil
import struct
import threading

from catalogue import Catalogue, CatalogueError, Scope
from document_intake import read_file, load_json, hash_bytes
from document_jobs import Queue, StaleReview, save_status
from embedding_index import Publication, Store
from embedding_index_jobs import request
from embedding_ledger import EmbeddingLedger, Stage
from openai_embeddings import EmbeddingConfig
from test_m4_document_jobs import Fixture
from usage_ledger import Units


class Acceptance(Fixture):
    def prepare(self, letter, text, locator='1.1', start='2023-01-01', end=None, predecessor=None):
        ident = letter * 32
        fields = {'edition_of':predecessor} if predecessor else {}
        self.upload(self.meta('.txt', id=ident, **fields), text.encode())
        version = self.q.review(ident, 1)['version']
        self.q.edit(ident, {'op':'metadata','version':version,'title':'Fictional handbook edition '+letter,
                             'authority':'normative','collection':'example','effective_from':start,'effective_to':end})
        version = self.q.review(ident, 1)['version']
        self.q.edit(ident, {'op':'rename','version':version,'index':0,'locator':locator})
        return ident

    def publication(self, ident, *, edition=None):
        review = self.q.review(ident, 1)
        change = {'version':review['version'],'collection':'example',
                  'confirm':True,'scope':{'context_revision':'a'*64,'dimensions':{},'applicability':{}},
                  'replacements':[],'active_snapshot':review['active_snapshot']}
        if edition:
            change['edition'] = edition
        return change

    def query(self, question, at, *, snapshot=None, citation=None):
        req = {'collections':['example'],'selected':'example','as_of':at,'selections':[],
               'context_revision':'a'*64,'dimensions':{}}
        if snapshot:
            return self.q.published_evidence(dict(req,snapshot=snapshot,citation_id=citation), reopen=True)
        return self.q.published_evidence(dict(req,question=question))

    def test_ordered_scope_and_document_history(self):
        first = self.prepare('a', 'Fictional original handbook.\n')
        change = self.publication(first)
        one = self.q.publish(first, change)['snapshot']
        self.assertEqual(self.q.publish(first,change)['snapshot'], one)
        second = self.prepare('b', 'Fictional second source.\n', locator='2.1')
        two = self.q.publish(second, self.publication(second))['snapshot']
        revised_scope = self.publication(second)
        revised_scope['scope']['context_revision'] = 'b'*64
        three = self.q.publish(second,revised_scope)['snapshot']
        self.assertEqual(self.q.publish(second,revised_scope)['snapshot'], three)
        selector = self.workspace/'published.json'
        old = selector.read_bytes()
        for keys in ([two,one,three], [one,three], [one,three,two], [one,two,two,three]):
            save_status(self.workspace, keys, filename=selector.name)
            with self.assertRaises(ValueError):
                self.q.review(first, 1)
            selector.write_bytes(old)
        older = self.workspace/('snapshot-published-'+one)/'catalogue.json'
        contents = older.read_bytes()
        older.write_bytes(contents+b' ')
        with self.assertRaisesRegex(ValueError,'snapshot changed'):
            self.query('2.1','2025-01-01')
        older.write_bytes(contents)
        with self.assertRaisesRegex(ValueError,'Start corrections'):
            self.q.edit(first, {'op':'rename','version':change['version'],'index':0,'locator':'7.1'})
        self.assertEqual(self.q._publication_state(verify_files=True),([one,two,three],None))

    def test_recovery_on_both_sides_of_snapshot_rename(self):
        first = self.prepare('a', 'Fictional original handbook.\n')
        committed = self.q.publish(first,self.publication(first))['snapshot']
        for letter, boundary in [('b','intent'),('c','renamed')]:
            job = self.prepare(letter, f'Fictional source {letter}.\n')
            change = self.publication(job)
            entered, release = threading.Event(), threading.Event()
            rename = Path.rename

            def stop_at_intent(root, value, **kwargs):
                save_status(root,value,**kwargs)
                if boundary=='intent' and kwargs.get('filename')=='published.json' and isinstance(value,dict):
                    raise KeyboardInterrupt

            def stop_after_rename(path, target):
                rename(path,target)
                if boundary=='renamed' and target.name.startswith('snapshot-published-'):
                    entered.set()
                    self.assertTrue(release.wait(5))
                    raise KeyboardInterrupt

            reader = Queue(self.workspace,self.chunker,request_only=True)
            self.addCleanup(reader.close)
            if boundary=='intent':
                with patch('document_jobs.save_status',stop_at_intent), self.assertRaises(KeyboardInterrupt):
                    self.q.publish(job,change)
                history,pending=reader._publication_state()
            else:
                with patch.object(Path,'rename',stop_after_rename), ThreadPoolExecutor(2) as threads:
                    writer = threads.submit(self.q.publish,job,change)
                    try:
                        self.assertTrue(entered.wait(5))
                        read = threads.submit(reader._publication_state)
                        with self.assertRaises(TimeoutError):
                            read.result(timeout=0.15)
                    finally:
                        release.set()
                    with self.assertRaises(KeyboardInterrupt):
                        writer.result(timeout=5)
                    history,pending=read.result(timeout=5)
            self.assertEqual(history[-1],committed)
            self.assertTrue(pending)
            self.assertEqual((self.workspace/('snapshot-published-'+pending)).exists(),boundary=='renamed')
            self.assertNotIn('R-'+job,reader._published_revisions())
            with self.assertRaisesRegex(ValueError,'interrupted publication'):
                self.q.edit(job,{'op':'rename','version':change['version'],'index':0,'locator':'4.1'})
            incomplete_selector = self.workspace/'.publication-selector-abcdefgh'
            incomplete_selector.touch(mode=0o600)
            self.assertEqual(self.q.publish(job,change)['snapshot'],pending)
            self.assertFalse(incomplete_selector.exists())
            self.assertEqual(self.q.publish(job,change)['snapshot'],pending)
            committed=pending

    def test_complete_renumbered_editions(self):
        first = self.prepare('a','Fictional cobalt tickets: twelve.\n')
        original = self.q.publish(first,self.publication(first))['snapshot']
        revision_one = 'R-'+first
        second = self.prepare('b','Fictional cobalt tickets: thirteen.\n','2.1','2024-01-01',predecessor=revision_one)
        two = self.q.publish(second,self.publication(second,edition={
            'predecessor':revision_one,'effective_from':'2024-01-01','confirm_same_date':False}))['snapshot']
        revision_two = 'R-'+second
        third = self.prepare('c','Fictional cobalt tickets: fourteen.\n','3.1','2024-01-01','2026-12-31',revision_two)
        competing = self.prepare('d','Fictional competing draft.\n','4.1','2025-01-01',predecessor=revision_two)
        correction = self.publication(third,edition={'predecessor':revision_two,'effective_from':'2024-01-01','confirm_same_date':False})
        with self.assertRaisesRegex(ValueError,'same effective date'):
            self.q.publish(third,correction)
        correction['edition']['confirm_same_date']=True
        final = self.q.publish(third,correction)['snapshot']
        self.assertEqual(self.q.publish(third,correction)['snapshot'],final)
        with self.assertRaisesRegex(ValueError,'current edition'):
            self.q.publish(competing,self.publication(competing,edition={
                'predecessor':revision_two,'effective_from':'2025-01-01','confirm_same_date':False}))
        self.assertIn('twelve',self.query('1.1','2023-12-31')['evidence'][0]['excerpt'])
        self.assertIn('fourteen',self.query('3.1','2024-01-01')['evidence'][0]['excerpt'])
        self.assertIn('fourteen',self.query('How many fictional cobalt tickets apply?','2024-01-01')['evidence'][0]['excerpt'])
        self.assertEqual(self.query('1.1','2024-01-01')['evidence'],[])
        self.assertEqual(self.query('3.1','2027-01-01')['evidence'],[])
        self.assertIn('twelve',self.query(None,'2023-12-31',snapshot=original,citation=revision_one+':document')['evidence']['excerpt'])
        self.assertIn('thirteen',self.query(None,'2024-01-01',snapshot=two,citation=revision_two+':document')['evidence']['excerpt'])
        directory, manifest, _, _ = self.q._published_snapshot(final)
        check = self.root/'invalid'
        shutil.copytree(directory,check)
        withdrawn = dict(manifest,documents=[*manifest['documents'][:-1],{**manifest['documents'][-1],'state':'withdrawn'}])
        save_status(check,withdrawn,filename='catalogue.json')
        cat=Catalogue(check,hash_bytes(read_file(check/'catalogue.json',4_000_000)),allow_real=True)
        self.assertFalse(cat._allowed(Scope(frozenset({'example'}),frozenset({'member'})),'example',{},date(2025,1,1)))
        save_status(check,dict(manifest,document_replacements=manifest['document_replacements'][:1]),filename='catalogue.json')
        with self.assertRaisesRegex(CatalogueError,'Disconnected'):
            Catalogue(check,hash_bytes(read_file(check/'catalogue.json',4_000_000)),allow_real=True)
        with self.assertRaisesRegex(ValueError,'publication_schema_unsupported'):
            self.q._publication_state(verify_files=True,legacy=True)

    def test_zero_work_reports_accounting_and_checks_older_index(self):
        first = self.prepare('a','Fictional cobalt tickets: twelve.\n')
        self.q.publish(first,self.publication(first))
        provider, indexes = self.root/'provider', self.root/'indexes'
        provider.mkdir(mode=0o700)
        indexes.mkdir(mode=0o700)
        ledger = EmbeddingLedger.create_initial(provider/'live.sqlite','UTC')
        store=Store(indexes)
        publication,_=Publication.current(self.q)
        config=EmbeddingConfig('text-embedding-3-small','0'*64)
        packed=struct.pack('<f',1)*config.dimensions
        store.install(self.q,publication,config,dict.fromkeys(dict(publication.rows),packed))
        alternate = EmbeddingConfig('text-embedding-3-large', '0'*64)
        alternate_path = store.path(publication.snapshot, alternate)
        selected_path = store.path(publication.snapshot, config)

        def check_ready(accounting_reason):
            original_ledger = ledger.path.read_bytes()
            for damaged in (False, True):
                with self.subTest(accounting_reason=accounting_reason, empty_alternate=damaged):
                    if damaged:
                        alternate_path.touch(mode=0o600)
                    try:
                        result = request(self.q, 'GET', {'model': config.model})
                        self.assertEqual((result['state'], result['cost'], result['input_tokens'],
                                          result['accounting_reason']), ('ready', 0, 0, accounting_reason))
                        self.assertEqual(result['indexes'], {
                            config.model: 'ready', alternate.model: 'unreadable' if damaged else 'missing'})
                        if damaged:
                            selected = request(self.q, 'GET', {'model': alternate.model})
                            self.assertEqual((selected['state'], selected['reason'], selected['indexes'],
                                              selected['accounting_reason']),
                                             ('unavailable', 'invalid_embedding_index', result['indexes'],
                                              accounting_reason))
                    finally:
                        alternate_path.unlink(missing_ok=True)
            self.assertEqual(ledger.path.read_bytes(), original_ledger)

        with patch.object(EmbeddingLedger, '_authorize_spending', side_effect=AssertionError('zero work')):
            check_ready(None)
            selected_bytes = selected_path.read_bytes()
            selected_path.write_bytes(b'')
            result = request(self.q, 'GET', {'model': config.model})
            self.assertEqual((result['state'], result['reason'], result['indexes'][config.model]),
                             ('unavailable', 'invalid_embedding_index', 'unreadable'))
            selected_path.write_bytes(selected_bytes)
            with ledger._transaction() as db:
                db.execute("UPDATE control SET fault='provider_overrun'")
            check_ready('accounting_fault')
            with ledger._transaction() as db:
                db.execute("UPDATE control SET fault=''")
                row, _, _, day, month = ledger._state(db)
                ledger._insert_operation(db, 'b'*32, 'index', 1, 'c'*64,
                                         [Stage(config.rates, Units(15, 0), 'c'*64)], row, day, month)
            check_ready('accounting_outstanding')
        later=self.prepare('b','Additional fictional document.\n','2.1')
        self.q.publish(later,self.publication(later))
        from embedding_index_jobs import earlier_index
        active=self.q._publications()[-1]
        self.assertEqual(earlier_index(self.q,store,config.model,active)[0],'ready')
        old=store.path(publication.snapshot,config)
        old.write_bytes(b'invalid')
        self.assertEqual(earlier_index(self.q,store,config.model,active)[0],'unreadable')
        old.unlink()
        self.assertEqual(earlier_index(self.q,store,config.model,active)[0],'missing')

        # Build the next publication from verified retained vectors. Estimates
        # reflect exact remaining inputs, and a different model cannot reuse them.
        old.write_bytes(selected_bytes)
        old.chmod(0o600)
        from embedding_index_jobs import cloud_plan
        work, estimate = cloud_plan(self.q, store, config.model, None, ledger, Publication.current(self.q)[0])
        self.assertEqual((estimate['reused'], estimate['inputs']), (1, 1))
        self.assertEqual(work.reused_index, store.read(publication, config).identity)
        self.assertGreater(estimate['input_tokens'], 0)
        _, alternate_estimate = cloud_plan(self.q, store, alternate.model, None, ledger, Publication.current(self.q)[0])
        self.assertEqual((alternate_estimate['reused'], alternate_estimate['inputs']), (0, 2))
