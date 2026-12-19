"""An empty destination check never consumes or launders existing history."""
import hashlib
import json
import sqlite3
import shutil
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import unittest
from unittest.mock import patch

import model_catalogue as models
from embedding_ledger import EmbeddingLedger, Stage
from migration_bundle import copy_store, install_files, inventory, publications, seal_bundle, verify_bundle
from document_jobs import Queue, process, save_status
from migration_transfer import unpack
from quota_admin import Administrator, EMPTY, Subject
from usage_ledger import Limits, Rates, Units
from site_migration import (MIGRATION_RECONCILIATION, require_empty_workspace, export_ledger,
                            baseline_digest, ledger_totals, require_empty_ledger, require_omitted_ledger, reconcile_migration,
                            reconciliation_review)


class MigrationDestinationTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.data = Path(folder)
        for name in ('documents/jobs', 'provider', 'indexes', 'tmp'):
            (self.data / name).mkdir(parents=True, mode=0o700)
        (self.data / 'documents').chmod(0o700)
        (self.data / 'provider/owner.lock').touch(mode=0o600)
        self.ledger = EmbeddingLedger.create_initial(self.data / 'provider/live.sqlite', 'UTC')

    def test_fresh_destination_is_accepted_without_writing_the_ledger(self):
        digest = hashlib.sha256(self.ledger.path.read_bytes()).digest()
        require_empty_workspace(self.data)
        require_empty_ledger(self.ledger)
        self.assertEqual(hashlib.sha256(self.ledger.path.read_bytes()).digest(), digest)

    def test_policy_audit_blocks_even_if_the_policy_remains_empty(self):
        result = self.ledger.admin_save_policy(Administrator(1, True), 'd'*32, 1, EMPTY)
        self.assertEqual(result['status'], 'saved')
        with self.assertRaisesRegex(ValueError, 'migration_ledger_not_empty'):
            require_empty_ledger(self.ledger)

    def test_paused_ledger_export_preserves_history_without_replacement(self):
        self.ledger.admin_save_policy(Administrator(1, True), 'f'*32, 1, EMPTY)
        before = self.ledger.path.read_bytes()
        with TemporaryDirectory() as directory:
            snapshot = Path(directory) / 'historical.sqlite'
            export_ledger(self.data, snapshot)
            with sqlite3.connect(snapshot) as db:
                row = db.execute('SELECT operation_id, actor FROM quota_policy_audit').fetchone()
                self.assertEqual(row, ('f'*32, 1))
            with self.assertRaises(FileExistsError):
                export_ledger(self.data, snapshot)
            self.assertEqual(self.ledger.path.read_bytes(), before)

    def test_concurrent_pause_invalidates_snapshot_boundary(self):
        expected = baseline_digest(self.ledger)
        self.ledger.pause_managed()
        target=self.data/'snapshot.sqlite'
        with self.assertRaisesRegex(ValueError,'migration_source_changed_during_export'):
            export_ledger(self.data,target,expected_source=expected)
        self.assertFalse(target.exists())

    def test_document_inventory_refuses_unrelated_private_files(self):
        path=self.data/'documents/jobs'/('a'*32)
        path.mkdir(mode=0o700)
        (path/'database.sql').touch(mode=0o600)
        with self.assertRaisesRegex(ValueError,'migration_unexpected_document_member'):
            inventory(self.data/'documents',document_locks=True)

    def test_export_owner_checks_the_actual_upload_kind(self):
        root = self.data/'documents'
        queue = Queue(root, self.data/'unused', request_only=True)
        self.addCleanup(queue.close)
        ident = 'a'*32
        queue.submit(dict(id=ident, actor=1, title='Fictional', collection='training',
                          processing='whole', kind='.txt', filename='fictional.txt'), b'Fictional original.')
        job = queue.path(ident)
        save_status(job, {'state':'failed','summary':None,'message':'Fictional stop'})
        entries = inventory(root, document_locks=True)
        self.assertEqual(publications(root, self.data/'indexes', entries), [])
        (job/'upload.md').touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, 'migration_unexpected_document_member'):
            publications(root, self.data/'indexes', inventory(root, document_locks=True))

    def test_retired_description_sidecar_is_not_exported(self):
        root=self.data/'documents'
        queue=Queue(root,self.data/'unused',request_only=True)
        self.addCleanup(queue.close)
        ident='a'*32
        queue.submit(dict(id=ident,actor=1,title='Fictional rules',collection='training',
                          processing='whole',kind='.txt',filename='rules.txt'), b'Fictional clause.\n')
        summary=process(root,queue.path(ident),self.data/'unused')
        save_status(queue.path(ident),{'state':'draft','summary':summary,'message':None})
        retired=queue.path(ident)/'descriptions.json'
        retired.touch(mode=0o600)
        scratch=Path(self.enterContext(TemporaryDirectory()))
        wp=scratch/'wordpress.jsonl'
        wp.touch(mode=0o600)
        bundle=scratch/'bundle'
        manifest=seal_bundle(self.data,bundle,wp)
        self.assertNotIn(retired.relative_to(self.data).as_posix(),manifest['files'])
        verify_bundle(bundle,hashlib.sha256((bundle/'manifest.json').read_bytes()).hexdigest())
        self.assertTrue(retired.exists())

    def test_reconciliation_is_atomic_and_idempotent_and_holds_stay_blocked(self):
        manifest='a'*64
        (self.data/'manifest.sha256').write_text(manifest)
        parent=Path(self.enterContext(TemporaryDirectory()))
        migrated=parent/'data'
        shutil.copytree(self.data,migrated)
        self.ledger=EmbeddingLedger(migrated/'provider/live.sqlite')
        self.data=migrated
        parked=parent/('migration-empty-'+manifest)/'provider'
        parked.mkdir(parents=True,mode=0o700)
        parked.parent.chmod(0o700)
        archive=parent/('migration-history-'+manifest)
        archive.mkdir(mode=0o700)
        baseline=parked/'live.sqlite'
        history=archive/'ledger.sqlite'
        before=self.ledger.path.read_bytes()
        for path in (baseline,history):
            path.write_bytes(before)
            path.chmod(0o600)
        check=dict(manifest=manifest,actor=5,historical_ledger=hashlib.sha256(before).hexdigest(),
                   destination_ledger=hashlib.sha256(before).hexdigest())
        history_ledger=EmbeddingLedger(history)
        with self.ledger._transaction() as db:
            self.ledger._latch(db,MIGRATION_RECONCILIATION)
        rates=Rates('fictional',1_000_000,1_000_000,0)
        stage=Stage(rates,Units(10,0),'b'*64)
        subject=Subject(9,('administrator',),('standard',))
        with history_ledger._transaction() as db:
            db.execute('UPDATE control SET limits=? WHERE singleton=1',(Limits(1000,None,0,rates,None).encode(),))
            history_ledger._advance_fresh_baseline(db)
            row, _, utc, _, _ = history_ledger._state(db)
            history_ledger.save_provider_funding(db, row, actor=9, utc=utc,
                                                 connections=['openai-default'], project='proj_fixture')
        history_ledger.start('d'*32,'index',subject,'c'*64,(stage,),index_month_cap=1000,project='proj_fixture')
        history_ledger.claim('d'*32,0,subject,'c'*64,stage,document_index=True,project='proj_fixture')
        history_ledger.recover_owner()
        check['historical_ledger']=hashlib.sha256(history.read_bytes()).hexdigest()
        with self.ledger._transaction(read_only=True) as db:
            blocked=reconciliation_review(self.data,self.ledger,db,check)
        self.assertIsNone(blocked['review'])
        self.assertTrue(blocked['history']['fault'])
        self.assertEqual((blocked['history']['active_requests'],blocked['history']['uncertain_cost']),(1,10))
        history.write_bytes(before)
        check['historical_ledger']=hashlib.sha256(before).hexdigest()
        with self.ledger._transaction(read_only=True) as db:
            reviewed=reconciliation_review(self.data,self.ledger,db,check)
        request=dict(check,review=reviewed['review'],project='proj_fixture',allocation_kind='shared',
                     allocation=1_000_000,other_cost=250_000,other_tokens=0,total_tokens=2000)
        self.ledger.pause_managed()
        with self.assertRaisesRegex(ValueError,'stale_migration_accounting_review'):
            reconcile_migration(self.data,self.ledger,request)
        with self.ledger._transaction(read_only=True) as db:
            request['review']=reconciliation_review(self.data,self.ledger,db,check)['review']
        with patch.object(self.ledger,'_advance_fresh_baseline',side_effect=RuntimeError('fictional interruption')):
            with self.assertRaisesRegex(RuntimeError,'fictional interruption'):
                reconcile_migration(self.data,self.ledger,request)
        with self.ledger._transaction(read_only=True) as db:
            self.assertEqual(db.execute('SELECT paused,fault FROM control').fetchone()[:],(1,MIGRATION_RECONCILIATION))
            self.assertFalse(self.ledger._has_migration_allocation(db))
        self.assertEqual(reconcile_migration(self.data,self.ledger,request),{'saved':True})
        applied=self.ledger.path.read_bytes()
        self.assertEqual(reconcile_migration(self.data,self.ledger,request),{'saved':True})
        self.assertEqual(self.ledger.path.read_bytes(),applied)
        self.assertEqual(history.read_bytes(),before)
        with self.assertRaisesRegex(ValueError,'migration_already_reconciled'):
            reconcile_migration(self.data,self.ledger,dict(request,other_cost=1))
        with self.ledger._transaction(read_only=True) as db:
            row,limits,_,_,month=self.ledger._state(db,read_only=True)
            self.assertEqual((row['paused'],row['fault'],limits.dollars_micro), (1,'',750_000))
            self.assertEqual(db.execute('SELECT count(*) FROM migration_allocation_audit').fetchone()[0],1)
            with self.assertRaisesRegex(ValueError,'migration_allocation_project_changed'):
                self.ledger._authorize_spending(db,month,limits,project='proj_other')

    def test_two_transfers_preserve_sealed_receipts_and_deduct_prior_commitments_once(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        wordpress = root/'wordpress.jsonl'
        wordpress.touch(mode=0o600)
        rates = Rates('fictional',1_000_000,1_000_000,0)
        admin = Administrator(1,True)
        project = 'proj_portable'

        def activity(ledger, key, amount, revision):
            ledger.admin_save_policy(admin,key*32,revision,EMPTY)
            stage = Stage(rates,Units(amount,0),'c'*64)
            subject = Subject(1,('administrator',),('standard',))
            ledger.start(key*32,'index',subject,'b'*64,(stage,),index_month_cap=100,project=project)
            ledger.claim(key*32,0,subject,'b'*64,stage,document_index=True,project=project)
            ledger.settle_stage(key*32,0,stage.binding,'fixture-'+key,stage.limits)
            ledger.finish(key*32)

        def transfer(source, site):
            data = root/site/'data'
            data.parent.mkdir(mode=0o700)
            data.mkdir(mode=0o700)
            for name in ('provider','documents','documents/jobs','indexes','tmp'):
                (data/name).mkdir(mode=0o700)
            (data/'provider/owner.lock').touch(mode=0o600)
            ledger = EmbeddingLedger.create_initial(data/'provider/live.sqlite','UTC')
            baseline = baseline_digest(ledger)
            bundle = root/('to-'+site)
            seal_bundle(source,bundle,wordpress)
            manifest = verify_bundle(bundle)
            digest = hashlib.sha256((bundle/'manifest.json').read_bytes()).hexdigest()
            install_files(data,bundle,digest,baseline=baseline,plan=digest+':'+'a'*64)
            bind = dict(actor=1,manifest=digest,historical_ledger=manifest['files']['ledger.sqlite'][1],
                        destination_ledger=baseline)
            with ledger._transaction(read_only=True) as db:
                state = reconciliation_review(data,ledger,db,bind)
            return data, ledger, bundle, bind, state

        with self.ledger._transaction() as db:
            db.execute('UPDATE control SET limits=?',(Limits(1000,100,0,rates,None).encode(),))
            self.ledger._advance_fresh_baseline(db)
            row, _, utc, _, _ = self.ledger._state(db)
            self.ledger.save_provider_funding(db, row, actor=1, utc=utc,
                                              connections=['openai-default'], project=project)
        activity(self.ledger,'a',10,1)
        b, ledger_b, first, bind, state = transfer(self.data,'B')
        self.assertEqual(state['defaults'],dict(project=None,allocation=1000,total_tokens=100,
                                                applicable_cost=10,applicable_tokens=10))
        # Re-exporting a fresh, unreconciled B must retain the authoritative
        # accounting, without promoting its empty administrative fault to a hold.
        _, _, forwarded, _, forwarded_state = transfer(b,'pending-destination')
        self.assertEqual((forwarded/'ledger.sqlite').read_bytes(),(first/'ledger.sqlite').read_bytes())
        self.assertEqual(forwarded_state['defaults'],state['defaults'])
        self.assertIsNotNone(forwarded_state['review'])
        reconcile_migration(b,ledger_b,dict(bind,review=state['review'],project=project,
                            allocation_kind='shared',allocation=1000,total_tokens=100,
                            other_cost=150,other_tokens=20))
        with ledger_b._transaction() as db:
            control, limits, utc, _, month = ledger_b._state(db)
            ledger_b.save_spending_limits(db,control,Limits(limits.dollars_micro,limits.tokens,0,rates,None),
                                          actor=1,utc=utc,month=month)
        activity(ledger_b,'b',5,1)
        c, ledger_c, second, bind, state = transfer(b,'C')
        sealed = next((second/'history').glob('*.sqlite'))
        self.assertEqual(sealed.read_bytes(),(first/'ledger.sqlite').read_bytes())
        self.assertEqual((state['history']['settlements'],state['history']['quota_audits']), (2,2))
        self.assertEqual((state['history']['settled_cost'],state['history']['settled_tokens']), (15,15))
        self.assertEqual(state['defaults'],dict(project=project,allocation=1000,total_tokens=100,
                                                applicable_cost=165,applicable_tokens=35))
        with ledger_c._transaction(read_only=True) as db:
            with patch.object(ledger_c,'clock',return_value=datetime(2030,1,1,tzinfo=timezone.utc)):
                expired = reconciliation_review(c,ledger_c,db,bind)['defaults']
            self.assertIsNone(expired['allocation'])
            self.assertIsNone(expired['total_tokens'])
        with self.assertRaisesRegex(ValueError,'migration_allocation_project_changed'):
            reconcile_migration(c,ledger_c,dict(bind,review=state['review'],project='proj_other',
                                allocation_kind='shared',allocation=1000,total_tokens=100,
                                other_cost=0,other_tokens=0))
        reconcile_migration(c,ledger_c,dict(bind,review=state['review'],project=project,
                            allocation_kind='shared',allocation=1000,total_tokens=100,
                            other_cost=0,other_tokens=0))
        with ledger_c._transaction(read_only=True) as db:
            _, limits, *_ = ledger_c._state(db,read_only=True)
            self.assertEqual((limits.dollars_micro,limits.tokens),(835,65))
        # A genuinely separate project carries its own confirmed commitments,
        # while earlier spending remains visible in the lifetime history.
        split, split_ledger, _, split_bind, split_state = transfer(b,'separate-project')
        reconcile_migration(split,split_ledger,dict(split_bind,review=split_state['review'],project='proj_split',
                            allocation_kind='independent',allocation=200,total_tokens=200,
                            other_cost=30,other_tokens=40))
        _, _, _, _, next_state = transfer(split,'shared-with-separate-project')
        self.assertEqual(next_state['defaults'],dict(project='proj_split',allocation=200,total_tokens=200,
                                                     applicable_cost=30,applicable_tokens=40))
        self.assertEqual((next_state['history']['settled_cost'],next_state['history']['settled_tokens']), (15,15))
        # The same sealed file in both inventory positions counts once. A
        # diverging ledger containing the same receipts cannot be installed.
        orphan = EmbeddingLedger.create_initial(root/'unrelated.sqlite','UTC')
        unexpected = second/'history'/(baseline_digest(orphan)+'.sqlite')
        shutil.copy2(orphan.path,unexpected)
        with self.assertRaisesRegex(ValueError,'migration_unrelated_accounting_history'):
            ledger_totals(second)
        unexpected.unlink()
        duplicate = second/'history'/(bind['historical_ledger']+'.sqlite')
        repeated = shutil.copy2(second/'ledger.sqlite',duplicate)
        self.assertEqual(ledger_totals(second)['rows']['embedding_stage'],2)
        alternate = EmbeddingLedger(repeated)
        alternate.pause_managed()
        repeated.rename(repeated.with_name(baseline_digest(alternate)+'.sqlite'))
        with self.assertRaisesRegex(ValueError,'migration_overlapping_accounting'):
            ledger_totals(second)

    def test_omitted_ledger_verifies_all_rows_beyond_the_fault(self):
        active = self.data/'active.sqlite'
        shutil.copyfile(self.ledger.path, active)
        active.chmod(0o600)
        staged = EmbeddingLedger(active)
        with staged._transaction() as db:
            staged._latch(db, MIGRATION_RECONCILIATION)
        require_omitted_ledger(staged, self.ledger)
        changed = self.data/'changed.sqlite'
        shutil.copyfile(self.ledger.path, changed)
        changed.chmod(0o600)
        competing = EmbeddingLedger(changed)
        competing.admin_save_policy(Administrator(1, True), 'd'*32, 1, EMPTY)
        with competing._transaction() as db:
            competing._latch(db, MIGRATION_RECONCILIATION)
        with staged._transaction(read_only=True) as expected, competing._transaction(read_only=True) as other:
            self.assertEqual(tuple(expected.execute('SELECT paused,fault FROM control').fetchone()),
                             tuple(other.execute('SELECT paused,fault FROM control').fetchone()))
        with self.assertRaisesRegex(ValueError, 'migration_ledger_not_empty'):
            require_omitted_ledger(competing, self.ledger)

    def test_export_reaps_a_detached_edit_stage_before_inventory(self):
        from document_jobs import Queue
        from document_intake import write_file
        from migration_bundle import verify_bundle
        documents=self.data/'documents'
        queue=Queue(documents,self.data/'unused')
        self.addCleanup(queue.close)
        ident='a'*32
        queue.submit(dict(id=ident,actor=1,title='Fixture',collection='example',kind='.txt',
                          processing='whole',filename='example.txt'),b'An original record.\n')
        self.assertTrue(queue.run_one())
        queue.close()
        stage=documents/'.publishing-abcdefgh'
        stage.mkdir(mode=0o700)
        abandoned=stage/('R-'+ident)
        abandoned.mkdir(mode=0o700)
        import os
        os.link(documents/('R-'+ident)/'original.txt',abandoned/'original.txt')
        write_file(abandoned/'source.md',b'Abandoned editable text.\n')
        scratch=Path(self.enterContext(TemporaryDirectory()))
        wordpress=scratch/'wordpress.jsonl'
        wordpress.touch(mode=0o600)
        bundle=scratch/'bundle'
        sealed=seal_bundle(self.data,bundle,wordpress)
        self.assertEqual(verify_bundle(bundle),sealed)
        self.assertFalse(stage.exists())
        self.assertEqual((bundle/'documents'/('R-'+ident)/'original.txt').read_bytes(),b'An original record.\n')

    def test_idle_export_preserves_model_assignments_and_supports_cancellation_before_handoff(self):
        selection = models.initialize(self.data/'provider')
        standard = selection['assignments']['standard']
        selection = models.assign(self.data/'provider', selection['revision'],
                                  {'standard': {**standard, 'effort':'high'}, 'advanced':None})
        (self.data/'provider/openai.key').touch(mode=0o600)
        (self.data/'tmp/ask-finished').mkdir(mode=0o700)
        source_digest = baseline_digest(self.ledger)
        scratch = Path(self.enterContext(TemporaryDirectory()))
        wordpress = scratch/'wordpress.jsonl'
        wordpress.touch(mode=0o600)
        bundle = scratch/'bundle'
        manifest = seal_bundle(self.data,bundle,wordpress)
        self.assertEqual(source_digest,baseline_digest(self.ledger))
        self.assertEqual(models.load(bundle),selection)
        self.assertNotIn('openai.key',manifest['files'])
        self.assertNotIn('tmp',manifest['files'])
        target = scratch/'data'
        target.mkdir(mode=0o700)
        for name in ('provider','documents','documents/jobs','indexes','tmp'):
            (target/name).mkdir(mode=0o700)
        (target/'provider/owner.lock').touch(mode=0o600)
        fresh = EmbeddingLedger.create_initial(target/'provider/live.sqlite','UTC')
        digest = hashlib.sha256((bundle/'manifest.json').read_bytes()).hexdigest()
        approved = dict(baseline=baseline_digest(fresh),plan=digest+':'+'c'*64)
        install_files(target,bundle,digest,stage_only=True,**approved)
        prepared = scratch/('migration-stage-'+digest)
        retained = scratch/('migration-history-'+digest)
        self.assertFalse(retained.exists())
        shutil.rmtree(prepared)
        self.assertEqual(require_empty_ledger(fresh),approved['baseline'])
        install_files(target,bundle,digest,stage_only=True,**approved)
        # Recovery after parking and moving the history, before selecting data.
        target.rename(scratch/('migration-empty-'+digest))
        (prepared/'history').rename(retained)
        install_files(target,bundle,digest,activate=True,**approved)
        self.assertEqual(models.load(target/'provider'),selection)
        self.assertEqual((retained/'ledger.sqlite').read_bytes(),(bundle/'ledger.sqlite').read_bytes())

    def test_selected_archive_is_validated_without_an_external_checksum(self):
        with TemporaryDirectory() as directory:
            slot = Path(directory)
            archive = slot/'renamed.zip'
            with ZipFile(archive, 'w') as out:
                out.writestr('bundle/manifest.json', '{}')
            unpack(archive, slot/'received')
            with self.assertRaisesRegex(ValueError, 'migration_format_unsupported'):
                verify_bundle(slot/'received/bundle')
            archive.write_bytes(archive.read_bytes()[:-22])
            with self.assertRaisesRegex(ValueError, 'migration_archive_invalid'):
                unpack(archive, slot/'invalid')
            with ZipFile(archive, 'w') as out:
                out.writestr('bundle/../outside', b'invalid path')
            with self.assertRaisesRegex(ValueError, 'migration_archive_member_invalid'):
                unpack(archive, slot/'invalid')
            self.assertFalse((slot/'outside').exists())

    def test_same_zip_transport_accepts_zip64_and_requires_free_space(self):
        with TemporaryDirectory() as directory:
            slot = Path(directory)
            archive = slot/'assistant.zip'
            # Force actual ZIP64 end records on a small fixture.
            with patch('zipfile.ZIP64_LIMIT', 128), ZipFile(archive, 'w') as out:
                out.writestr('bundle/manifest.json', b'x'*4096)
            self.assertIn(b'PK\x06\x06', archive.read_bytes())
            with patch('migration_transfer.shutil.disk_usage') as space:
                space.return_value.free = 4095
                with self.assertRaisesRegex(ValueError, 'migration_archive_space'):
                    unpack(archive, slot/'received')
            self.assertFalse((slot/'received').exists())
            unpack(archive, slot/'received')
            self.assertEqual((slot/'received/bundle/manifest.json').read_bytes(), b'x'*4096)

    def test_unchanged_immutable_publication_files_share_only_destination_storage(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root/'documents'
            source.mkdir(mode=0o700)
            revision = 'R-' + 'a'*32 + '-original.txt'
            paths = []
            for digest in ('1'*64, '2'*64):
                snap = source/('snapshot-published-'+digest)
                snap.mkdir(mode=0o700)
                record = snap/revision
                record.touch(mode=0o600)
                record.write_bytes(b'Original evidence.\n')
                paths.append(record.relative_to(source))
            entries = inventory(source, document_locks=True)
            copied = root/'copied'
            copy_store(source, copied, entries, documents=True)
            self.assertTrue((copied/paths[0]).samefile(copied/paths[1]))
            self.assertFalse((copied/paths[0]).samefile(source/paths[0]))
            self.assertEqual(inventory(copied, document_locks=True), entries)
            (source/paths[1]).write_bytes(b'Unreviewed bytes.\n')
            with self.assertRaisesRegex(ValueError, 'migration_store_copy_changed'):
                copy_store(source, root/'refused', entries, documents=True)

    def test_existing_documents_credentials_and_private_slots_block(self):
        paths = [('documents/published.json', 'migration_documents_not_empty'),
                 ('provider/openai.key', 'migration_provider_not_empty'),
                 ('tmp/ask-fixture', 'migration_temporary_state_present')]
        for name, reason in paths:
            with self.subTest(name=name):
                path = self.data / name
                path.touch(mode=0o600)
                try:
                    with self.assertRaisesRegex(ValueError, reason):
                        require_empty_workspace(self.data)
                finally:
                    path.unlink()


if __name__ == '__main__':
    unittest.main()
