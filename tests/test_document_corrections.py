"""Manual source corrections through the existing private document owner."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from document_jobs import Queue, StaleReview
from embedding_index import Publication
from migration_bundle import inventory, publications
from test_m4_document_intake import pdf_bytes


class CorrectionTests(TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(tmp)/'documents'
        self.root.mkdir(mode=0o700)
        self.indexes = Path(tmp)/'indexes'
        self.indexes.mkdir(mode=0o700)
        self.q = Queue(self.root, Path(tmp)/'unused')
        self.addCleanup(self.q.close)
        self.ident = 'a'*32
        self.scope = dict(context_revision='0'*64, dimensions={}, applicability={})

    def upload(self, original, kind='.txt', date=None):
        self.original=original
        self.q.submit(dict(id=self.ident, actor=1, title='Operator manual', collection='example',
                           kind=kind, processing='whole', filename='manual'+kind), original)
        self.assertTrue(self.q.run_one())
        if date is not None:
            self.edit('metadata',title='Operator manual',collection='example',authority='normative',
                      effective_from=date,effective_to=None)

    def view(self, focus=0, page=1, *, snapshot=None, base=None, query=''):
        request=dict(snapshot=snapshot,collection='example',page=page,focus=focus,query=query,mode='sequence')
        if base is not None:
            request['correction_base']=base
        return self.q.document_view(self.ident,request)

    def edit(self, op, *, base=None, **change):
        if base is not None:
            change['correction_base']=base
        return self.q.edit(self.ident,dict(op=op,version=self.q.review(self.ident,1)['version'],**change))

    def publication(self, *, correction=False, edges=()):
        review=self.q.review(self.ident,1)
        return dict(version=review['version'],collection='example',
                    active_snapshot=review['active_snapshot'],confirm=True,scope=self.scope,
                    replacements=list(edges),**({'correction':True} if correction else {}))

    def begin(self, snapshot):
        self.q.correction(self.ident,dict(snapshot=snapshot,cancel=False,version=None))

    def test_blanks_add_table_edit_remove_and_portable_projection(self):
        raw=pdf_bytes([['Schedule','Speed     65     km/h','Keep this row'],[],[],['Last page']])
        self.upload(raw,'.pdf')
        old=self.q.review(self.ident,1)['version']
        self.edit('add',index=-1,page=3,text='Transcribed requirement.\n',locator='')
        self.assertEqual(self.q.review(self.ident,1)['blank_pages'],[2,3])
        with self.assertRaises(StaleReview):
            self.q.edit(self.ident,dict(version=old,op='remove',index=0))
        with self.assertRaises(ValueError):
            self.edit('add',index=-1,page=9,text='Incorrect page',locator='')
        with self.assertRaises(ValueError):
            self.edit('add',index=-1,page=3,text='<!-- Page 8 -->',locator='')
        # Split the original cross-page passage at its first page, then edit the table.
        first=self.view()['selected']
        self.assertGreater(first['lines'][1],first['lines'][0])
        card=self.view()['selected']
        self.assertEqual(len(card['segments']),1)
        self.edit('wording',index=0,texts=[card['segments'][0]['text'].replace('65','68')])
        self.assertIn('68',self.view()['selected']['text'])
        self.assertEqual(self.view(query='Transcribed requirement')['passages'][0]['pages'],[3,3])
        self.assertEqual(self.q.original(self.ident)[0],raw)
        snapshot=self.q.publish(self.ident,self.publication())['snapshot']
        current,cat=Publication.current(self.q)
        self.assertEqual(current.snapshot,snapshot)
        self.assertTrue(any('68' in p.excerpt for p in cat.passages.values()))
        self.assertTrue(any('Transcribed requirement' in p.excerpt for p in cat.passages.values()))
        self.assertEqual(publications(self.root,self.indexes,inventory(self.root,document_locks=True)),[snapshot])

    def test_corrected_draft_can_be_deleted(self):
        self.upload(b'Original wording.\n')
        stale=self.q.review(self.ident,1)['delete_version']
        self.edit('wording',index=0,texts=['Reviewed wording.\n'])
        with self.assertRaises(StaleReview):
            self.q.delete_draft(self.ident,dict(version=stale,confirm=True))
        version=self.q.review(self.ident,1)['delete_version']
        self.assertTrue(self.q.delete_draft(self.ident,dict(version=version,confirm=True))['deleted'])
        self.assertFalse((self.root/('R-'+self.ident)).exists())

    def test_cancel_and_resume_correction_without_new_edition(self):
        self.upload(b'Old wording.\nAnother line.\n',date='2022-01-01')
        self.edit('split',index=0,after=1,locator='2.2')
        base=self.q.publish(self.ident,self.publication())['snapshot']
        self.begin(base)
        self.edit('wording',base=base,index=0,texts=['Cancelled.\n'])
        self.q.correction(self.ident,dict(snapshot=base,cancel=True,version=self.q.review(self.ident,1)['version']))
        self.assertEqual(self.q._publications(),[base])
        self.assertIn('Old wording',self.view(snapshot=base)['selected']['text'])
        self.begin(base)
        noop=self.q.publish(self.ident,self.publication(correction=True))
        self.assertEqual(noop['snapshot'],base)
        self.assertFalse(noop['changed'])
        self.edit('wording',base=base,index=0,texts=['Corrected extraction.\n'])
        self.edit('remove',base=base,index=1)
        self.edit('add',base=base,index=0,page=1,text='Extra source sentence.\n',locator='')
        request=self.publication(correction=True)
        real_replace=Path.rename
        def fail_once(path,target):
            if str(target).startswith(str(self.root/'snapshot-published-')):
                raise OSError('one-shot fixture interruption')
            return real_replace(path,target)
        with patch.object(Path,'rename',fail_once), self.assertRaises(OSError):
            self.q.publish(self.ident,request)
        self.assertEqual(self.q._selector()[0],[base])
        self.assertIsNotNone(self.q._selector()[1])
        current=self.q.publish(self.ident,request)['snapshot']
        self.assertEqual(self.q.publish(self.ident,request)['snapshot'],current)
        self.assertNotEqual(current,base)
        self.assertEqual(self.q._publications(),[base,current])
        directory,manifest,sources,_=self.q._published_snapshot(current)
        doc,=manifest['documents']
        self.assertEqual(doc['revision'],'R-'+self.ident)
        self.assertEqual(doc['effective_from'],'2022-01-01')
        self.assertEqual(doc['collections'],['example'])
        self.assertEqual(self.q.library_original('example',current,'R-'+self.ident)[1],self.original)
        self.assertNotIn(b'Old wording',(directory/doc['path']).read_bytes())
        self.assertNotIn(b'Another line',(directory/doc['path']).read_bytes())
        self.assertEqual(publications(self.root,self.indexes,inventory(self.root,document_locks=True)),[base,current])

    def test_oversized_split_repeated_labels_and_late_match(self):
        from document_jobs import CorrectionRefused
        self.upload(('A'*11800+' Straße indexed '+ 'B'*300+'\nEnd of policy.\n').encode())
        selected=self.view()['selected']
        old=selected['id']
        self.assertTrue(selected['oversized'])
        self.assertNotIn('segments',selected)
        self.assertIsNotNone(selected['inline_split'])
        result=self.view(query='STRASSE indexed')
        self.assertIn('Straße indexed',result['passages'][0]['text'])
        self.assertLessEqual(len(result['passages'][0]['text']),550)
        with self.assertRaisesRegex(CorrectionRefused,'split_required'):
            self.edit('wording',index=0,texts=['Unsafe whole replacement'])
        self.edit('split',index=0,after=0,locator='7.4')
        self.edit('rename',index=0,locator='7.4')
        first,second = (self.view(focus=n)['selected'] for n in range(2))
        self.assertEqual(first['id'],old)
        self.assertNotEqual(first['id'],second['id'])
        self.assertEqual(first['label'],second['label'])
        self.assertEqual((first['text']+second['text']).encode(),self.original)
        self.assertFalse(first['oversized'])
        new=first['segments'][0]['text'].replace('A','É',1)
        self.edit('wording',index=0,texts=[new])
        self.q.publish(self.ident,self.publication())
        self.assertFalse(list(self.root.glob('snapshot-preview-*')))
        self.assertFalse(list(self.q.jobs.glob('*/preview.json')))

    def test_stale_correction_requires_a_named_restart(self):
        self.upload(b'Before noon.\n')
        base=self.q.publish(self.ident,self.publication())['snapshot']
        self.begin(base)
        self.edit('wording',base=base,index=0,texts=['Unapplied changes.\n'])
        request=self.publication(correction=True)
        other='b'*32
        from test_m4_document_jobs import publication
        self.q.submit(dict(id=other,actor=1,title='Another document',collection='example',kind='.txt',
                           processing='whole',filename='other.txt'),b'Other verified text.\n')
        self.assertTrue(self.q.run_one())
        current=self.q.publish(other,publication(self.q,other))['snapshot']
        review=self.q.review(self.ident,1)
        self.assertTrue(review['stale_correction'])
        with self.assertRaises(ValueError):
            self.q.publish(self.ident,request)
        with self.assertRaises(StaleReview):
            self.begin(current)
        self.q.correction(self.ident,dict(snapshot=current,cancel=False,version=review['version'],restart=True))
        self.assertEqual(self.view(base=current)['selected']['text'],'Before noon.\n')

    def test_interrupted_edit_stages_are_removed_by_delete(self):
        import ctypes,os
        from types import SimpleNamespace
        from document_jobs import Queue
        for before in (True,False):
            with self.subTest(before=before):
                self.upload(b'Unchanged original wording.\n')
                native=ctypes.CDLL(None,use_errno=True).renameat2
                def exchange(*args):
                    if not before:
                        assert native(*args)==0
                    os._exit(23)
                pid=os.fork()
                if not pid:
                    with patch('ctypes.CDLL',return_value=SimpleNamespace(renameat2=exchange)):
                        self.edit('wording',index=0,texts=['Corrected wording.\n'])
                    os._exit(1)
                self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid,0)[1]),23)
                self.assertTrue(list(self.root.glob('.publishing-*')))
                reader=Queue(self.root,self.q.chunker,request_only=True)
                self.addCleanup(reader.close)
                self.assertEqual(reader.original(self.ident)[0],self.original)
                self.assertTrue(reader.delete_draft(self.ident,dict(version=reader.review(self.ident,1)['delete_version'],confirm=True))['deleted'])
                self.assertFalse(list(self.root.rglob('original.txt')))
                self.assertFalse(list(self.root.glob('.publishing-*')))
                self.assertEqual(publications(self.root,self.indexes,inventory(self.root,document_locks=True)),[])

    def test_interrupted_legacy_preview_cleanup_leaves_review_and_publication_usable(self):
        import os
        from test_m4_document_jobs import legacy_preview
        self.upload(b'Legacy wording.\n')
        base=self.q.publish(self.ident,self.publication())['snapshot']
        preview=legacy_preview(self.q,self.ident,marked=False)
        unlink=os.unlink
        def stop_after_catalogue(path,*args,**kwargs):
            unlink(path,*args,**kwargs)
            if path=='catalogue.json':
                os._exit(24)
        pid=os.fork()
        if not pid:
            with patch('os.unlink',stop_after_catalogue):
                self.begin(base)
            os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid,0)[1]),24)
        self.assertFalse(preview.exists())
        self.assertFalse((self.q.path(self.ident)/'preview.json').exists())
        directory,_,_,_=self.q._published_snapshot(base)
        self.assertTrue((directory/'catalogue.json').is_file())
        self.assertEqual(self.q.original(self.ident)[0],self.original)
        self.begin(base)
        self.assertEqual(publications(self.root,self.indexes,inventory(self.root,document_locks=True)),[base])
        self.edit('wording',base=base,index=0,texts=['New approved wording.\n'])
        updated=self.q.publish(self.ident,self.publication(correction=True))['snapshot']
        self.assertNotEqual(updated,base)
        self.assertFalse(list(self.root.glob('snapshot-preview-*')))

    def test_unverified_stage_blocks_deletion_before_commit(self):
        self.upload(b'Original draft.\n')
        stage=self.root/'.publishing-abcdefgh'
        stage.mkdir(mode=0o700)
        (stage/'outside').symlink_to(self.root/('R-'+self.ident))
        with self.assertRaisesRegex(ValueError,'Unverified publication stage'):
            self.q.delete_draft(self.ident,dict(version=self.q.review(self.ident,1)['delete_version'],confirm=True))
        self.assertTrue(stage.is_dir())
        self.assertEqual(self.q.original(self.ident)[0],self.original)
