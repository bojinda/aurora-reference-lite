"""Disposable upload fixtures. No operational WordPress, ledger or agreement data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'knowledge'))
import document_jobs as jobs
import document_intake as intake
from test_m4_document_intake import pdf_bytes

# Exact output contract fixture, not a substitute for the actual upstream executable.
FAKE = '''import json,sys
from pathlib import Path
assert sys.argv[2]=='--out' and sys.argv[4]=='--paragraph-files'
source=Path(sys.argv[1]);out=Path(sys.argv[3]); assert source.suffix=='.pdf'
full='<!-- Page 1 -->\\nARTICLE 1\\nTraining\\n1.1 First provision.\\n1.2 Second provision.\\n'
(out/'00_full_extracted.md').write_text(full)
rows=[('article','',full.split('\\n',1)[1]),('paragraph','1.1','# Article 1 — Training\\n\\n## Paragraph 1.1\\n\\n1.1 First provision.\\n'),('paragraph','1.2','# Article 1 — Training\\n\\n## Paragraph 1.2\\n\\n1.2 Second provision.\\n')]
(out/'contract_chunks.jsonl').write_text(''.join(json.dumps(dict(file_name=f'fixture-{i}.md',article='1',title='Training',chunk_type=kind,paragraph=p,source_pdf=source.name,page_start=1,page_end=1,text=text))+'\\n' for i,(kind,p,text) in enumerate(rows)))
'''

class Fixture(unittest.TestCase):
    workspace_name = 'private'

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.root.chmod(0o700)
        self.workspace=self.root/self.workspace_name;self.workspace.mkdir(mode=0o700)
        self.chunker=self.root/'fixture_chunker.py';self.chunker.write_text(FAKE)
        self.q=jobs.Queue(self.workspace,self.chunker);self.addCleanup(self.q.close)
    def meta(self,kind='.pdf',processing='whole',id='a'*32,**kw):
        return dict(id=id,actor=1,title='Fictional memo',collection='example',kind=kind,processing=processing,filename='source'+kind,**kw)
    def pdf(self):return pdf_bytes([['ARTICLE 1','Training','1.1 First provision.','1.2 Second provision.']])
    def upload(self,meta,data):
        status=self.q.submit(meta,data);self.assertEqual(status['state'],'queued')
        self.assertTrue(self.q.run_one());return self.q.status(meta['id'])
    def extracted_page(self, ident, page):
        return self.q.document_view(ident, {'snapshot':None, 'collection':'example', 'page':page,
                                            'focus':None, 'query':'', 'mode':'text'})
    def rev(self,meta):return self.workspace/('R-'+meta['id'])

def publication(queue, ident, **change):
    review = queue.review(ident,1)
    return dict(dict(version=review['version'],collection='example',confirm=True,replacements=[],
                     active_snapshot=review['active_snapshot'],
                     scope=dict(context_revision='0'*64,dimensions={},applicability={})),**change)


def legacy_preview(queue, ident, *, marked=True, pinned=True):
    """A predecessor archive record, created only for compatibility tests."""
    revision = 'R-'+ident
    working, source, raw, _, _, review, version = queue._draft(ident)
    reviewed = dict(review,state='published',reviewed_blank_pages=intake.flagged_pages(source))
    doc,data,source = intake.reviewed_document(queue.root, revision, review=reviewed)
    folder = queue.root/('snapshot-preview-'+os.urandom(16).hex())
    folder.mkdir(mode=0o700)
    name = revision+'-'+source['original']
    intake.write_file(folder/name,raw)
    intake.write_file(folder/doc['path'],data)
    digest, mapping, _ = intake.verify_snapshot(folder, dict(schema_version=1, synthetic_only=False, dimensions={},
        collections=[dict(id=review['collections'][0],applicability={})], documents=[doc], replacements=[]),
        {revision:dict(source,original=name)})
    if marked:
        intake.write_json(folder/intake.PREVIEW_MARKER,dict(snapshot=folder.name,revision=revision,catalogue_sha256=digest))
    if pinned:
        jobs.save_status(queue.path(ident),dict(snapshot=folder.name,version=version,catalogue_sha256=digest,
                                               source_map_sha256=mapping,passages=len(doc['passages'])),filename='preview.json')
    return folder


class JobTests(Fixture):
    def delete_request(self, ident):
        return {'version':self.q.review(ident, 1)['delete_version'],'confirm':True}

    def test_drafts_paginate_and_an_invalid_job_stays_local(self):
        for index in range(21):
            ident=f'{index:032x}'
            self.q.submit(self.meta('.txt',id=ident), b'Fictional memo.')
        (self.q.path(f'{1:032x}')/'status.json').write_text('{')
        first, second=self.q.draft_page(1),self.q.draft_page(2)
        self.assertEqual((first['total'],len(first['jobs']),len(second['jobs'])),(21,20,1))
        self.assertEqual(first['jobs'][1],{'id':f'{1:032x}','state':'unavailable'})
        self.assertEqual(first['jobs'][2]['state'],'queued')
        self.assertEqual(second['jobs'][0]['id'],f'{20:032x}')

    def test_predecessor_sidecar_blocks_unpublished_draft_deletion(self):
        meta = self.meta('.txt')
        ident = meta['id']
        self.upload(meta, b'Fictional original.\n')
        sidecar = self.q.path(ident)/'descriptions.json'
        sidecar.touch(mode=0o600)
        with self.assertRaisesRegex(jobs.DraftDeletionRefused,'retired description records'):
            self.q.delete_draft(ident, self.delete_request(ident))
        self.assertTrue(sidecar.is_file())

    def test_interruption_before_intent_preserves_draft(self):
        meta = self.meta('.txt')
        ident = meta['id']
        raw = b'Fictional draft.\n'
        self.upload(meta, raw)
        stage = self.workspace/('.deleting-'+ident)
        mkdir = Path.mkdir

        def interrupt_after_mkdir(path, *args, **kwargs):
            mkdir(path, *args, **kwargs)
            if path==stage:
                # A stopped process can leave an incomplete atomic-write file.
                intake.write_file(stage/'.status-abcdefgh', b'{')
                raise KeyboardInterrupt

        change = self.delete_request(ident)
        with patch.object(Path,'mkdir',interrupt_after_mkdir), self.assertRaises(KeyboardInterrupt):
            self.q.delete_draft(ident, change)
        self.assertEqual(self.q.original(ident)[0], raw)
        self.assertEqual(self.delete_request(ident), change)
        self.assertFalse(stage.exists())

    def test_recovery_at_each_deletion_boundary(self):
        ident = 'a'*32
        stage = self.workspace/('.deleting-'+ident)
        for boundary in ('intent', 'job', 'revision', 'preview', 'detached',
                         'partial cleanup', 'removed directory', 'removed intent'):
            with self.subTest(boundary=boundary):
                self.upload(self.meta('.txt'), b'Fictional draft.\n')
                version = self.q.review(ident, 1)['version']
                snapshot = legacy_preview(self.q, ident)
                change = self.delete_request(ident)
                rename, replace, remove, unlink = Path.rename, os.replace, jobs.shutil.rmtree, Path.unlink
                moves = {'job':self.q.path(ident), 'revision':self.workspace/('R-'+ident),
                         'preview':snapshot, 'detached':stage/'intent.json'}

                def interrupt_rename(path, dest):
                    rename(path, dest)
                    if moves.get(boundary)==path:
                        raise KeyboardInterrupt

                def interrupt_replace(path, dest):
                    replace(path, dest)
                    if boundary=='intent' and dest==stage/'intent.json':
                        raise KeyboardInterrupt

                def interrupt_cleanup(path):
                    if boundary=='partial cleanup':
                        next(path.iterdir()).unlink()
                        raise KeyboardInterrupt
                    remove(path)
                    if boundary=='removed directory':
                        raise KeyboardInterrupt

                def interrupt_unlink(path):
                    unlink(path)
                    if boundary=='removed intent' and path==stage/'detached.json':
                        raise KeyboardInterrupt

                with patch.object(Path,'rename',interrupt_rename), patch.object(os,'replace',interrupt_replace), \
                     patch.object(jobs.shutil,'rmtree',interrupt_cleanup), patch.object(Path,'unlink',interrupt_unlink):
                    with self.assertRaises(KeyboardInterrupt):
                        self.q.delete_draft(ident, change)
                self.q.close()
                self.q = jobs.Queue(self.workspace, self.chunker)
                self.addCleanup(self.q.close)
                self.assertEqual(self.q.draft_page(1)['jobs'], [])
                self.assertEqual(self.q.draft_page(1)['jobs'], [])
                for path in (stage, snapshot, moves['job'], moves['revision']):
                    self.assertFalse(path.exists(), path.name)

    def test_recovery_preserves_live_replacements_after_detachment(self):
        meta = self.meta('.txt')
        ident = meta['id']
        stage = self.workspace/('.deleting-'+ident)
        raw = b'Fictional original.\n'
        self.upload(meta, raw)
        change = self.delete_request(ident)
        version = self.q.review(ident, 1)['version']
        snapshot = legacy_preview(self.q, ident)
        with patch.object(jobs.shutil,'rmtree',side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.q.delete_draft(ident, change)
        self.assertTrue((stage/'detached.json').exists())
        # Restore live paths with different directory identities. A retry must
        # remove only the detached generation, even under reused names.
        jobs.shutil.copytree(stage/ident, self.q.path(ident))
        jobs.shutil.copytree(stage/self.rev(meta).name, self.rev(meta))
        jobs.shutil.copytree(stage/snapshot.name, snapshot)
        (snapshot/intake.PREVIEW_MARKER).unlink()
        from catalogue import Catalogue, Scope
        manifest_hash = intake.hash_bytes((snapshot/'catalogue.json').read_bytes())
        cat = Catalogue(snapshot, manifest_hash, allow_real=True)
        scope = Scope(frozenset({'example'}),frozenset({'member'}))
        citation = self.rev(meta).name+':document'
        self.assertEqual(self.q.draft_page(1)['jobs'][0]['id'], ident)
        self.assertEqual(self.q.draft_page(1)['jobs'][0]['id'], ident)
        self.assertFalse(stage.exists())
        self.assertEqual(self.q.original(ident)[0], raw)
        self.assertEqual(cat.reopen(scope, {}, date(2030,1,1), 'example', citation)['excerpt'], raw.decode())
        self.assertEqual((snapshot/(self.rev(meta).name+'-original.txt')).read_bytes(), raw)

    def test_publication_cannot_overtake_interrupted_deletion(self):
        meta = self.meta('.txt')
        ident = meta['id']
        self.upload(meta, b'Fictional original.\n')
        other = self.meta('.txt', id='b'*32)
        self.upload(other,b'Fictional subsequent document.\n')
        confirmed = publication(self.q,other['id'])
        change = self.delete_request(ident)
        rename = Path.rename

        def interrupt_after(target):
            def move(path, dest):
                rename(path, dest)
                if path==target:
                    raise KeyboardInterrupt
            return move

        with patch.object(Path,'rename',interrupt_after(self.q.path(ident))):
            with self.assertRaises(KeyboardInterrupt):
                self.q.delete_draft(ident, change)

        with patch.object(Path,'rename',interrupt_after(self.rev(meta))):
            with self.assertRaises(KeyboardInterrupt):
                self.q.publish(other['id'],confirmed)
        self.assertFalse((self.workspace/'published.json').exists())
        self.assertFalse(any(self.workspace.glob('snapshot-published-*')))
        result = self.q.publish(other['id'],confirmed)
        self.assertTrue(result['published'])
        self.assertEqual(self.q.original(other['id'])[0],b'Fictional subsequent document.\n')

    def test_recovery_refuses_replaced_target_before_detachment(self):
        meta = self.meta('.txt')
        ident = meta['id']
        self.upload(meta, b'Fictional original.\n')
        version = self.q.review(ident, 1)['version']
        snapshot = legacy_preview(self.q, ident)
        rename = Path.rename

        def stop_after_job(path, dest):
            rename(path, dest)
            if path==self.q.path(ident):
                raise KeyboardInterrupt

        with patch.object(Path,'rename',stop_after_job), self.assertRaises(KeyboardInterrupt):
            self.q.delete_draft(ident, self.delete_request(ident))
        backup = self.root/'preview-before-replacement'
        snapshot.rename(backup)
        jobs.shutil.copytree(backup, snapshot)
        (snapshot/intake.PREVIEW_MARKER).unlink()
        with self.assertRaisesRegex(ValueError, 'Deletion target changed'):
            self.q.draft_page(1)['jobs']
        self.assertTrue((snapshot/'catalogue.json').is_file())
        self.assertTrue((self.rev(meta)/'original.txt').is_file())

    def test_delete_confirms_upload_instance_and_review_version(self):
        meta = self.meta('.txt')
        ident = meta['id']
        raw = b'Fictional policy.\n'
        self.upload(meta, raw)
        binding = self.q.path(ident)/'meta.json'
        legacy_binding = intake.load_json(binding)
        legacy_binding.pop('instance')
        jobs.save_status(binding.parent, legacy_binding, filename=binding.name)
        review = self.q.review(ident, 1)
        legacy_preview(self.q, ident)
        old_pointer = self.q._preview_record(ident)
        self.assertEqual(self.q.review(ident, 1)['version'], review['version'])
        self.assertEqual(self.q._preview_record(ident), old_pointer)
        self.assertEqual(intake.load_json(binding), legacy_binding)
        legacy = self.delete_request(ident)
        with self.assertRaises(jobs.StaleReview):
            self.q.delete_draft(ident, {'version':review['version'],'confirm':True})
        self.q.delete_draft(ident, legacy)

        self.upload(meta, raw)
        first = self.delete_request(ident)
        self.q.delete_draft(ident, first)
        self.upload(meta, raw)
        self.assertEqual(self.q.review(ident, 1)['version'], review['version'])
        for stale in (legacy, first, {'version':review['version'],'confirm':True}):
            with self.assertRaises(jobs.StaleReview):
                self.q.delete_draft(ident, stale)
        current = self.delete_request(ident)
        self.q.edit(ident, {'version':review['version'],'op':'rename','index':0,'locator':'policy'})
        with self.assertRaises(jobs.StaleReview):
            self.q.delete_draft(ident, current)
        self.assertEqual(self.q.original(ident)[0], raw)
        self.assertTrue(self.q.delete_draft(ident, self.delete_request(ident))['deleted'])

    def test_delete_refuses_incomplete_snapshot_inventory(self):
        meta = self.meta('.txt')
        ident = meta['id']
        raw = b'Fictional draft.\n'
        self.upload(meta, raw)
        change = self.delete_request(ident)
        iterdir = Path.iterdir
        def fail_after_first_entry(path):
            yield next(iter(iterdir(path)))
            raise PermissionError('Fictional inventory read failed')
        with patch.object(Path, 'iterdir', side_effect=[iter(iterdir(self.workspace)),
                                                        fail_after_first_entry(self.workspace)]):
            with self.assertRaises(PermissionError):
                self.q.delete_draft(ident, change)
        self.assertEqual(self.q.original(ident)[0], raw)
        self.assertFalse((self.workspace/('.deleting-'+ident)).exists())
        (self.workspace/'snapshot-invalid').mkdir(mode=0o700)
        with self.assertRaises(jobs.DraftDeletionRefused):
            self.q.delete_draft(ident, change)
        self.assertEqual(self.q.original(ident)[0], raw)
        self.assertFalse((self.workspace/('.deleting-'+ident)).exists())

    def test_delete_draft_removes_all_verified_previews_and_preserves_other_documents(self):
        meta = self.meta('.txt')
        ident = meta['id']
        self.upload(meta, b'First policy.\n')
        first = legacy_preview(self.q, ident, pinned=False)
        second = legacy_preview(self.q, ident, marked=False)
        other = self.meta('.txt', id='b'*32)
        self.upload(other, b'Other policy.\n')
        other_snapshot = legacy_preview(self.q, other['id'])
        (self.rev(meta)/'unrelated-link').symlink_to(self.rev(other), target_is_directory=True)
        intake.write_file(self.q.path(ident)/'upload.txt', b'First policy.\n')
        self.assertEqual(self.q.delete_draft(ident, self.delete_request(ident)), {'id':ident,'deleted':True})
        for path in (first, second, self.q.path(ident), self.rev(meta)):
            self.assertFalse(path.exists(), path.name)
        self.assertEqual(self.q.original(other['id'])[0], b'Other policy.\n')
        self.assertTrue(other_snapshot.is_dir())

    def test_delete_refuses_while_worker_extracts(self):
        meta = self.meta('.txt')
        ident = meta['id']
        self.q.submit(meta, b'Worker fixture.\n')
        processing, finish = threading.Event(), threading.Event()
        popen = jobs.subprocess.Popen

        def pause_worker(*args, **kwargs):
            processing.set()
            self.assertTrue(finish.wait(5))
            return popen(*args, **kwargs)

        with patch.object(jobs.subprocess, 'Popen', side_effect=pause_worker), ThreadPoolExecutor(1) as pool:
            worker = pool.submit(self.q.run_one)
            try:
                self.assertTrue(processing.wait(5))
                with self.assertRaises(jobs.DraftDeletionRefused):
                    self.q.delete_draft(ident, {'version':'0'*64,'confirm':True})
                self.assertTrue((self.q.path(ident)/'upload.txt').is_file())
            finally:
                finish.set()
            self.assertTrue(worker.result(timeout=5))
        self.assertEqual(self.q.original(ident)[0], b'Worker fixture.\n')

    def test_delete_draft_refuses_published_revision_and_snapshot_reference(self):
        meta = self.meta('.txt')
        ident = meta['id']
        self.upload(meta, b'Private policy.\n')
        path = self.rev(meta)/'review.json'
        change = self.delete_request(ident)
        draft = path.read_bytes()
        review = intake.decode_json(draft)
        jobs.save_status(self.rev(meta), {**review,'state':'published'}, filename='review.json')
        with self.assertRaises(jobs.DraftDeletionRefused):
            self.q.delete_draft(ident, change)
        path.write_bytes(draft)
        legacy_preview(self.q,ident,marked=False,pinned=False)
        with self.assertRaises(jobs.DraftDeletionRefused):
            self.q.delete_draft(ident,change)
        record = self.q.publish(ident,publication(self.q,ident))
        self.assertTrue(record['published'])
        with self.assertRaises(jobs.DraftDeletionRefused):
            self.q.delete_draft(ident,change)
        self.assertEqual(self.q.original(ident)[0], b'Private policy.\n')

    def test_new_upload_limit_five_mib(self):
        self.assertEqual(jobs.MAX_UPLOAD, 5 * 1024 * 1024)
        raw = b'%PDF-1.4\n' + b' ' * (jobs.MAX_UPLOAD - 9)
        self.assertEqual(len(raw), jobs.MAX_UPLOAD)
        jobs.valid_upload(self.meta(), raw)
        with self.assertRaises(ValueError):
            self.q.submit(self.meta(), raw + b' ')
        self.assertEqual(self.q.draft_page(1)['jobs'], [])
        self.assertEqual(jobs.MAX_RETAINED_ORIGINAL, 16 * 1024 * 1024)
    def test_whole_text_one_passage_even_with_headings(self):
        m=self.meta('.md');raw=b'# Memorandum\r\n## 1.1\r\nFirst\r\n## 1.2\r\nSecond\r\n';r=self.upload(m,raw)
        self.assertEqual(r['state'],'draft');self.assertEqual(r['summary']['suggested_passages'],1)
        self.assertEqual((self.rev(m)/'original.md').read_bytes(),raw)
        review=intake.load_json(self.rev(m)/'review.json');self.assertEqual(review['state'],'draft');self.assertEqual(review['passages'][0]['locator'],'document')
        self.assertEqual(review['effective_from'],None);self.assertFalse((self.rev(m)/'contract_chunks.jsonl').exists())
        self.assertIn('Second',self.extracted_page(m['id'],1)['text'])
        with self.assertRaises(ValueError):intake.reviewed_document(self.workspace,'R-'+m['id'])
        review['state']='published';(self.rev(m)/'review.json').write_text(json.dumps(review))
        doc,_,_=intake.reviewed_document(self.workspace,'R-'+m['id']);self.assertEqual(len(doc['passages']),1)
    def test_whole_pdf_preserves_numbers_and_pages(self):
        m=self.meta();raw=pdf_bytes([['Memorandum','120','First paragraph.'],['Second paragraph.','37']]);r=self.upload(m,raw)
        self.assertEqual(r['state'],'draft');self.assertEqual(r['summary']['suggested_passages'],1);self.assertEqual(r['summary']['reported_pdf_pages'],2)
        self.assertEqual((self.rev(m)/'original.pdf').read_bytes(),raw);self.assertIn('\n120\n',self.extracted_page(m['id'],1)['text']);self.assertIn('\n37\n',self.extracted_page(m['id'],2)['text'])
        review=intake.load_json(self.rev(m)/'review.json');review['state']='published';(self.rev(m)/'review.json').write_text(json.dumps(review))
        doc,_,source=intake.reviewed_document(self.workspace,'R-'+m['id']);self.assertEqual(len(doc['passages']),1);self.assertEqual(source['processing'],'whole')
    def test_structured_invokes_chunker_and_maps_records(self):
        m=self.meta(processing='structured');raw=self.pdf();r=self.upload(m,raw)
        self.assertEqual(r['state'],'draft');self.assertEqual(r['summary']['mapped_paragraphs'],2)
        self.assertEqual((self.rev(m)/'original.pdf').read_bytes(),raw);self.assertTrue((self.rev(m)/'contract_chunks.jsonl').exists())
        self.assertFalse((self.q.path(m['id'])/'upload.pdf').exists())
    def test_upload_retry_same_id_and_changed_data_refused(self):
        m=self.meta('.txt');raw=b'A memo.';self.upload(m,raw)
        self.assertEqual(self.q.submit(m,raw)['state'],'draft');self.assertFalse(self.q.run_one())
        with self.assertRaisesRegex(ValueError,'already used'):self.q.submit(m,b'Different')
        self.assertEqual((self.rev(m)/'original.txt').read_bytes(),raw)
    def test_invalid_metadata_and_content_rejected(self):
        m=self.meta();m['collection']='synthetic-a'
        with self.assertRaises(ValueError):self.q.submit(m,self.pdf())
        m=self.meta('.txt',processing='structured')
        with self.assertRaises(ValueError):self.q.submit(m,b'text')
        with self.assertRaises(ValueError):self.q.submit(self.meta(),b'mislabeled')
        m=self.meta();m['filename']='../source.pdf'
        with self.assertRaises(ValueError):self.q.submit(m,self.pdf())
        self.assertEqual(self.q.draft_page(1)['jobs'],[])
    def test_failed_pdf_retained_and_no_draft(self):
        m=self.meta();raw=b'%PDF-1.4\nNot a valid PDF';r=self.upload(m,raw)
        self.assertEqual(r['state'],'failed');self.assertFalse(self.rev(m).exists())
        self.assertEqual((self.q.path(m['id'])/'upload.pdf').read_bytes(),raw)
        self.assertFalse(self.q.run_one())
    def test_interruption_retains_original_and_does_not_rerun(self):
        m=self.meta('.txt');self.q.submit(m,b'private text');jobs.save_status(self.q.path(m['id']),dict(state='processing',summary=None,message=None))
        self.assertFalse(self.q.run_one());self.assertEqual(self.q.status(m['id'])['state'],'failed')
        self.assertEqual((self.q.path(m['id'])/'upload.txt').read_bytes(),b'private text')
    def test_oversize_whole_warns_does_not_split_or_truncate(self):
        m=self.meta('.txt');raw=b'a\n'*300;r=self.upload(m,raw)
        self.assertEqual(r['state'],'draft');self.assertEqual(r['summary']['oversized_suggestions'],1);self.assertEqual(r['summary']['suggested_passages'],1)
        self.assertEqual((self.rev(m)/'source.md').read_bytes(),raw)
    def test_blank_pdf_review_required(self):
        m=self.meta();r=self.upload(m,pdf_bytes([['Memorandum'],[]]));self.assertEqual(r['state'],'draft');self.assertEqual(r['summary']['blank_pages'],[2]);self.assertTrue(self.extracted_page(m['id'],2)['blank'])
        review=intake.load_json(self.rev(m)/'review.json');review['state']='published';(self.rev(m)/'review.json').write_text(json.dumps(review))
        with self.assertRaisesRegex(ValueError,'Blank PDF'):intake.reviewed_document(self.workspace,'R-'+m['id'])
    def test_exclusive_worker(self):
        with self.assertRaises(BlockingIOError):jobs.Queue(self.workspace,self.chunker)
    @unittest.skipUnless(os.environ.get('TCRC_TEST_CHUNKER'),'Set TCRC_TEST_CHUNKER to the actual checkout script')
    def test_real_chunker_executable(self):
        self.q.chunker=Path(os.environ['TCRC_TEST_CHUNKER']).resolve(strict=True)
        m=self.meta(processing='structured');r=self.upload(m,self.pdf());self.assertEqual(r['state'],'draft');self.assertEqual(r['summary']['mapped_articles'],1);self.assertEqual(r['summary']['mapped_paragraphs'],2)

class PublishedDeletionTests(Fixture):
    workspace_name = 'documents'

    def setUp(self):
        super().setUp()
        (self.root/'indexes').mkdir(mode=0o700)

    def publish(self, key, wording):
        ident = key*32
        self.upload(self.meta('.txt', id=ident), wording)
        return self.q.publish(ident,publication(self.q,ident))['snapshot']

    def prepare_removal(self, ident, snapshot):
        request = dict(collection='example', snapshot=snapshot, confirm=True, finish=False)
        self.assertEqual(self.q.remove_published(ident, request), {'pending': ident})
        return dict(request, snapshot=None, finish=True)

    def test_removal_reuses_verified_checkpoint(self):
        self.verify_checkpoint_reuse(legacy_receipt=False)

    def test_old_receipt_reuses_checkpoint_after_interrupted_cleanup(self):
        self.verify_checkpoint_reuse(legacy_receipt=True)

    def verify_checkpoint_reuse(self, *, legacy_receipt):
        wording = b'Fictional survivor.\n'
        self.publish('a', wording)
        published = self.publish('b', b'Fictional first target.\n')
        self.q.remove_published('b'*32, self.prepare_removal('b'*32, published))
        checkpoint, = self.q._publications()
        retained = self.workspace/('snapshot-published-'+checkpoint)
        before = {item.name: item.read_bytes() for item in retained.iterdir()}
        inode = retained.stat().st_ino

        published = self.publish('c', b'Fictional second target.\n')
        request = self.prepare_removal('c'*32, published)
        stage = self.workspace/('.deleting-'+'c'*32)
        receipt_file = stage/'publication.json'
        receipt = intake.load_json(receipt_file)
        relative = retained.relative_to(self.root).as_posix()
        self.assertEqual(receipt['replacement'], checkpoint)
        if legacy_receipt:
            # 0.9.22 included the surviving checkpoint as a cleanup target.
            receipt['paths'][relative] = self.q._purge_entry(retained)
            jobs.save_status(stage, receipt, filename=receipt_file.name)

            # Checkpoint verification must precede selecting it.
            manifest = retained/'catalogue.json'
            manifest.write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError, 'Published snapshot changed'):
                self.q.remove_published('c'*32, request)
            self.assertEqual(self.q._selector(), ([checkpoint, published], None))
            manifest.write_bytes(before[manifest.name])

            def interrupt(directory, *args, **kwargs):
                self.assertEqual(directory, stage/'snapshot')
                (directory/'catalogue.json').unlink()
                raise OSError('fixture interrupted cleanup')

            with patch('document_jobs.shutil.rmtree', side_effect=interrupt):
                with self.assertRaisesRegex(OSError, 'interrupted cleanup'):
                    self.q.remove_published('c'*32, request)
            self.assertEqual(self.q._selector(), ([checkpoint], None))
            self.assertEqual(intake.load_json(receipt_file), receipt)
            self.assertEqual(self.q.remove_published('c'*32, dict(request, finish=False)), {'pending': 'c'*32})

        self.assertEqual(self.q.remove_published('c'*32, request), {'deleted': True, 'id': 'c'*32})
        if not legacy_receipt:
            self.assertNotIn(relative, receipt['paths'])
        self.assertEqual(self.q._publication_state(verify_files=True), ([checkpoint], None))
        self.assertEqual(retained.stat().st_ino, inode)
        self.assertEqual({item.name: item.read_bytes() for item in retained.iterdir()}, before)
        self.assertEqual(self.q.library_original('example', checkpoint, 'R-'+'a'*32)[1], wording)
        self.assertFalse(stage.exists())
        for key in ('b', 'c'):
            self.assertFalse(self.q.path(key*32).exists())
            self.assertFalse((self.workspace/('R-'+key*32)).exists())
            self.assertFalse(any(key*32 in item.name for item in self.workspace.rglob('*')))


if __name__=='__main__':unittest.main()
