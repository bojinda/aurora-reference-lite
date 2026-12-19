"""Offline intake tests; only disposable fictional files, never live state."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'knowledge'))
import document_intake as intake


def pdf_bytes(pages):
    # Small valid PDF with real text layers and physical pages; stdlib only.
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', None,
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    children = []
    for page in pages:
        n = len(objects)+1
        children.append(f'{n} 0 R')
        commands = ['BT /F1 12 Tf 72 720 Td']
        for i, text in enumerate(page):
            if i: commands.append('0 -20 Td')
            commands.append('('+text.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')+') Tj')
        commands.append('ET')
        stream='\n'.join(commands).encode('ascii')
        objects.extend([f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {n+1} 0 R >>'.encode(),
                        f'<< /Length {len(stream)} >>\nstream\n'.encode()+stream+b'\nendstream'])
    objects[1]=f'<< /Type /Pages /Count {len(children)} /Kids [{" ".join(children)}] >>'.encode()
    out=bytearray(b'%PDF-1.4\n'); offsets=[0]
    for i, body in enumerate(objects,1):
        offsets.append(len(out));out.extend(f'{i} 0 obj\n'.encode()+body+b'\nendobj\n')
    xref=len(out);out.extend(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode())
    for offset in offsets[1:]:out.extend(f'{offset:010} 00000 n \n'.encode())
    out.extend(f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(out)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.workspace=self.root/'private';self.workspace.mkdir(mode=0o700)
        self.source=self.root/'input.md';self.source.write_bytes(b'# Example\r\n\r\n## 2.1 Training\r\n\r\n20 tokens.\r\n\r\n## 3.1 Eligibility\r\nSupervised work.\r\n')
    def draft(self,source=None,rev='R1',chunks=None):
        return intake.draft(self.workspace,source or self.source,'DOC',rev,'Fictional agreement','example','normative','2030-01-01',chunks=chunks)
    def review(self,rev='R1',**changes):
        path=self.workspace/rev/'review.json';data=json.loads(path.read_text());data.update(state='published',**changes);path.write_text(json.dumps(data));return data



class IntakeTests(Fixture):
    def test_text_original_and_exact_ranges(self):
        result=self.draft();self.assertEqual(result['suggested_passages'],3)
        self.review();doc,data,source=intake.reviewed_document(self.workspace,'R1')
        self.assertEqual((self.workspace/'R1/original.md').read_bytes(),self.source.read_bytes())
        self.assertEqual(data,self.source.read_bytes().replace(b'\r\n',b'\n'))
        self.assertEqual([p['locator'] for p in doc['passages']],['preamble','2.1','3.1'])
        for p in doc['passages']:
            a,b=p['lines'];self.assertEqual(p['sha256'],intake.hash_bytes(b''.join(data.splitlines(keepends=True)[a-1:b])))
        self.assertIsNone(source['pages'][0]['page'])
    def test_unreviewed_is_not_publishable(self):
        self.draft()
        with self.assertRaisesRegex(ValueError,'reviewed publication'):intake.reviewed_document(self.workspace,'R1')
    def test_duplicate_does_not_modify_original(self):
        self.draft();old=(self.workspace/'R1/original.md').read_bytes();self.source.write_text('new')
        with self.assertRaisesRegex(ValueError,'already exists'):self.draft()
        self.assertEqual((self.workspace/'R1/original.md').read_bytes(),old)
    def test_invalid_utf8_and_mislabeled_pdf_leave_no_draft(self):
        self.source.write_bytes(b'\xff\xff')
        with self.assertRaises(ValueError):self.draft()
        self.source.write_bytes(b'%PDF-1.4')
        with self.assertRaisesRegex(ValueError,'mismatch'):self.draft()
        self.assertEqual(list(self.workspace.iterdir()),[])
    def test_source_tampering_rejected(self):
        self.draft();self.review();(self.workspace/'R1/source.md').write_text('tampered')
        with self.assertRaisesRegex(ValueError,'changed'):intake.reviewed_document(self.workspace,'R1')
    def test_coverage_gap_rejected(self):
        self.draft();r=json.loads((self.workspace/'R1/review.json').read_text());self.review(passages=r['passages'][1:])
        with self.assertRaisesRegex(ValueError,'not indexed'):intake.reviewed_document(self.workspace,'R1')
    def test_duplicate_locator_rejected(self):
        self.draft();r=json.loads((self.workspace/'R1/review.json').read_text());r['passages'][1]['locator']=r['passages'][0]['locator'];self.review(passages=r['passages'])
        with self.assertRaisesRegex(ValueError,'Duplicate locator'):intake.reviewed_document(self.workspace,'R1')
    def test_overlapping_lines_rejected(self):
        self.draft();r=json.loads((self.workspace/'R1/review.json').read_text());r['passages'][1]['lines'][0]=1;self.review(passages=r['passages'])
        with self.assertRaisesRegex(ValueError,'Overlapping'):intake.reviewed_document(self.workspace,'R1')
    def test_private_directory_required(self):
        self.workspace.chmod(0o755)
        with self.assertRaisesRegex(ValueError,'private'):self.draft()
    def test_symlink_source_refused(self):
        alias=self.root/'alias.md';alias.symlink_to(self.source)
        with self.assertRaises(OSError):self.draft(alias)
    def test_oversized_passage_requires_review(self):
        self.source.write_text('## 2.1\n'+('line\n'*220));r=self.draft();self.assertEqual(r['oversized_suggestions'],1);self.review()
        with self.assertRaisesRegex(ValueError,'split'):intake.reviewed_document(self.workspace,'R1')
    def test_pdf_requires_chunker_output(self):
        p=self.root/'source.pdf';p.write_bytes(pdf_bytes([['ARTICLE 1','1.1 Training','20 tokens.']]))
        with self.assertRaisesRegex(ValueError,'Contract Chunker'):self.draft(p)
        self.assertEqual(list(self.workspace.iterdir()),[])


class ChunkerImportTests(Fixture):
    def bundle(self, full=None, rows=None):
        self.pdf=self.root/'source.pdf'
        self.pdf.write_bytes(pdf_bytes([['Intro','ARTICLE 1','Training','1.1 20 tokens.'],[],['1.2 Supervised.','ADDENDA','Rates table.']]))
        self.chunks=self.root/'chunks';self.chunks.mkdir(mode=0o700,exist_ok=True)
        self.full=full or ('<!-- Page 1 -->\nIntro\nARTICLE 1\nTraining\n1.1 20 tokens.\n\n'
            '<!-- Page 2 -->\n\n<!-- Page 3 -->\n1.2 Supervised.\nADDENDA\nRates table.\n')
        self.rows=rows if rows is not None else [
            self.row('article','1','', 'ARTICLE 1\nTraining\n1.1 20 tokens.\n\n<!-- Page 2 -->\n\n<!-- Page 3 -->\n1.2 Supervised.\n'),
            self.row('paragraph','1','1.1','1.1 20 tokens.\n\n<!-- Page 2 -->\n\n<!-- Page 3 -->\n'),
            self.row('paragraph','1','1.2','1.2 Supervised.\n')]
        self.write_bundle()
        return self.pdf,self.chunks
    def row(self,kind,article,paragraph,body,title='Training'):
        # Exact public Contract Chunker JSONL format. Paragraph title is generated,
        # and both paragraph rows deliberately carry the article's coarse pages.
        text=body if kind=='article' else f'# Article {article} — {title or "Untitled"}\n\n## Paragraph {paragraph}\n\n{body}'
        return dict(file_name=f'{kind}-{article}-{paragraph}.md',article=article,title=title,
                    chunk_type=kind,paragraph=paragraph,source_pdf='source.pdf',page_start=1,page_end=3,text=text)
    def write_bundle(self):
        (self.chunks/'00_full_extracted.md').write_text(self.full,encoding='utf-8')
        (self.chunks/'contract_chunks.jsonl').write_text(''.join(json.dumps(row,ensure_ascii=False)+'\n' for row in self.rows),encoding='utf-8')
    def imported(self):return self.draft(self.pdf,chunks=self.chunks)
    def test_existing_chunker_records_map_to_full_extraction_and_review_gaps(self):
        self.bundle();r=self.imported()
        self.assertEqual((r['article_records'],r['paragraph_records'],r['mapped_articles'],r['mapped_paragraphs']),(1,2,1,2))
        self.assertEqual(r['reported_pdf_pages'],3);self.assertEqual(r['blank_pages'],[2]);self.assertEqual(r['unassigned_ranges'],2)
        self.assertEqual(r['unmapped_or_conflicting_records'],0)
        self.assertEqual((self.workspace/'R1/source.md').read_bytes(),self.full.encode())
        self.assertEqual((self.workspace/'R1/original.pdf').read_bytes(),self.pdf.read_bytes())
        self.assertEqual((self.workspace/'R1/contract_chunks.jsonl').read_bytes(),(self.chunks/'contract_chunks.jsonl').read_bytes())
        self.review()
        with self.assertRaisesRegex(ValueError,'Blank PDF'):intake.reviewed_document(self.workspace,'R1')
        self.review(reviewed_blank_pages=[2]);doc,data,source=intake.reviewed_document(self.workspace,'R1')
        self.assertEqual([p['locator'] for p in doc['passages']],['unassigned-1','article-1-context-1','1.1','1.2','unassigned-2'])
        self.assertEqual([p['page'] for p in source['pages']],[1,2,3])
        lines=intake.source_lines(data);p=next(p for p in doc['passages'] if p['locator']=='1.2');a,b=p['lines']
        self.assertEqual(''.join(lines[a-1:b]),'1.2 Supervised.\n')
        p1=next(p for p in doc['passages'] if p['locator']=='1.1')
        self.assertEqual(intake.pages_for_span(lines,source['pages'],*p1['lines']),[1])
        self.assertEqual(intake.pages_for_span(lines,source['pages'],a,b),[3])
        self.assertNotIn('## Paragraph',data.decode())
        self.assertIn('Rates table.',data.decode())
    def test_index_source_mismatch_refused_without_draft(self):
        self.bundle();self.rows[0]['source_pdf']='other.pdf';self.write_bundle()
        with self.assertRaisesRegex(ValueError,'filename mismatch'):self.imported()
        self.assertEqual(list(self.workspace.iterdir()),[])
    def test_noncontiguous_page_markers_refused(self):
        self.bundle();self.full=self.full.replace('<!-- Page 2 -->','<!-- Page 4 -->');self.write_bundle()
        with self.assertRaisesRegex(ValueError,'noncontiguous'):self.imported()
    def test_blank_extraction_refused(self):
        self.bundle(full='<!-- Page 1 -->\n\n<!-- Page 2 -->\n');
        with self.assertRaisesRegex(ValueError,'No usable'):self.imported()
    def test_mismatching_paragraph_retains_text_for_review(self):
        self.bundle();self.rows[2]['text']=self.rows[2]['text'].replace('Supervised.','Changed.');self.write_bundle()
        r=self.imported();self.assertEqual(r['mapped_paragraphs'],1);self.assertEqual(r['unmapped_or_conflicting_records'],1)
        self.review(reviewed_blank_pages=[2]);doc,data,_=intake.reviewed_document(self.workspace,'R1');lines=intake.source_lines(data)
        self.assertTrue(any('1.2 Supervised.' in ''.join(lines[p['lines'][0]-1:p['lines'][1]]) for p in doc['passages']))
        self.assertFalse(any(p['locator']=='1.2' for p in doc['passages']))
    def test_repeated_locator_is_never_silently_chosen(self):
        full='<!-- Page 1 -->\nARTICLE 1\nTraining\n1.1 Alpha.\n1.1 Beta.\n'
        self.bundle(full=full,rows=[self.row('article','1','','ARTICLE 1\nTraining\n1.1 Alpha.\n1.1 Beta.\n'),
              self.row('paragraph','1','1.1','1.1 Alpha.\n'),self.row('paragraph','1','1.1','1.1 Beta.\n')])
        r=self.imported();self.assertEqual(r['duplicate_locator_labels'],1);self.assertEqual(r['duplicate_index_filenames'],1)
        review=json.loads((self.workspace/'R1/review.json').read_text());labels=[x['locator'] for x in review['passages']]
        self.assertNotIn('1.1',labels);self.assertIn('1.1-review-1',labels);self.assertIn('1.1-review-2',labels)
    def test_ambiguous_repeated_text_is_not_guessed(self):
        full='<!-- Page 1 -->\nARTICLE 1\nTraining\n1.1 Same.\n1.1 Same.\n'
        self.bundle(full=full,rows=[self.row('article','1','','ARTICLE 1\nTraining\n1.1 Same.\n1.1 Same.\n'),self.row('paragraph','1','1.1','1.1 Same.\n')])
        r=self.imported();self.assertEqual(r['mapped_paragraphs'],0);self.assertEqual(r['unmapped_or_conflicting_records'],1)
        self.review();doc,_,_=intake.reviewed_document(self.workspace,'R1');self.assertEqual([p['locator'] for p in doc['passages']],['article-1'])
    def test_overlapping_records_do_not_drop_text(self):
        self.bundle();self.rows[1]['text']+='1.2 Supervised.\n';self.write_bundle()
        r=self.imported();self.assertEqual(r['mapped_paragraphs'],0);self.assertEqual(r['unmapped_or_conflicting_records'],2)
        self.review(reviewed_blank_pages=[2]);doc,data,_=intake.reviewed_document(self.workspace,'R1');self.assertTrue(any(p['locator']=='article-1' for p in doc['passages']))
    def test_source_map_and_index_are_checked_on_review(self):
        self.bundle();self.imported();self.review(reviewed_blank_pages=[2]);path=self.workspace/'R1/source.json'
        original=path.read_text();data=json.loads(original);data['pages'][0]['lines'][1]-=1;path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,'Page map'):intake.reviewed_document(self.workspace,'R1')
        path.write_text(original);(self.workspace/'R1/contract_chunks.jsonl').write_text('{}\n')
        with self.assertRaisesRegex(ValueError,'index changed'):intake.reviewed_document(self.workspace,'R1')
    def test_no_extra_pdf_extraction_dependency(self):
        self.bundle();r=self.imported();self.assertEqual(r['state'],'draft')


class CatalogueIntegration(Fixture):
    def publish_queue(self, raw, ranges, number='a', start='2030-01-01', queue=None, edges=()):
        from document_jobs import Queue
        if queue is None:
            queue=Queue(self.workspace,self.root/'unused')
            self.addCleanup(queue.close)
        ident=number*32
        queue.submit(dict(id=ident,actor=1,title='Fictional agreement',collection='example',kind='.md',
                          processing='whole',filename='source.md'),raw)
        self.assertTrue(queue.run_one())
        review_file=self.workspace/('R-'+ident)/'review.json'
        saved=intake.load_json(review_file)
        saved.update(passages=ranges,effective_from=start)
        from document_jobs import save_status
        save_status(review_file.parent,saved,filename=review_file.name)
        review=queue.review(ident,1)
        change=dict(version=review['version'],collection='example',confirm=True,replacements=list(edges),
                    scope=dict(context_revision='0'*64,dimensions={},applicability={}),
                    active_snapshot=review['active_snapshot'])
        return queue,queue.publish(ident,change)['snapshot']

    def test_publish_validate_retrieve_and_default_refusal(self):
        from catalogue import Catalogue, CatalogueError, Scope
        from datetime import date
        raw=b'Training requires 20 tokens.\n'
        queue,snapshot=self.publish_queue(raw,[dict(locator='2.1',lines=[1,1],references=[])])
        folder,_,_,digest=queue._published_snapshot(snapshot)
        revision='R-'+'a'*32
        cat=Catalogue(folder,digest,allow_real=True)
        with self.assertRaises(CatalogueError): Catalogue(folder,digest)
        scope=Scope(frozenset({'example'}),frozenset({'member'}))
        result=cat.retrieve(scope,{},date(2030,1,1),'Article 2.1',selected='example')
        self.assertEqual(result['status'],'candidate_evidence')
        self.assertEqual(cat.reopen(scope,{},date(2030,1,1),'example',revision+':2.1'),result['evidence'][0])
        officer=Scope(frozenset({'example'}),frozenset({'officer'}))
        hidden=cat.retrieve(officer,{},date(2030,1,1),'Article 2.1')
        self.assertEqual((hidden['status'],hidden['evidence']),('unresolved_reference',[]))
        self.assertEqual((folder/(revision+'-original.md')).read_bytes(),raw)

    def test_five_mib_reviewed_source(self):
        from catalogue import Catalogue, CatalogueError, Scope, read_pinned
        from datetime import date
        raw=(b'x'*10239+b'\n')*512
        self.assertEqual(len(raw),intake.MAX_TEXT)
        queue,snapshot=self.publish_queue(raw,[dict(locator=f'1.{n}',lines=[n,n],references=[]) for n in range(1,513)])
        directory,_,_,digest=queue._published_snapshot(snapshot)
        revision='R-'+'a'*32
        cat=Catalogue(directory,digest,allow_real=True)
        self.assertEqual((directory/(revision+'.md')).read_bytes(),raw)
        scope=Scope(frozenset({'example'}),frozenset({'member'}))
        self.assertEqual(cat.reopen(scope,{},date(2030,1,1),'example',revision+':1.512')['excerpt'],raw[-10240:].decode())
        with self.assertRaises(CatalogueError): read_pinned(directory,revision+'.md',intake.hash_bytes(raw))

    def test_reviewed_amendment(self):
        from catalogue import Catalogue, Scope
        from datetime import date
        queue,_=self.publish_queue(b'20 tokens.\nSupervised work.\n',
            [dict(locator='2.1',lines=[1,1],references=[]),dict(locator='3.1',lines=[2,2],references=[])])
        old_id='R-'+'a'*32
        new_id='R-'+'b'*32
        _,snap=self.publish_queue(b'30 tokens.\n', [dict(locator='A.1',lines=[1,1],references=[])],
            number='b',start='2030-07-01',queue=queue,
            edges=[dict(predecessor=old_id+':2.1',successor=new_id+':A.1',effective_from='2030-07-01')])
        directory,_,_,digest=queue._published_snapshot(snap)
        cat=Catalogue(directory,digest,allow_real=True)
        scope=Scope(frozenset({'example'}),frozenset({'member'}))
        old=cat.retrieve(scope,{},date(2030,6,30),'Article 2.1')
        new=cat.retrieve(scope,{},date(2030,7,1),'Article 2.1')
        self.assertEqual([x['citation_id'] for x in old['evidence']],[old_id+':2.1'])
        self.assertEqual([x['citation_id'] for x in new['evidence']],[new_id+':A.1'])


if __name__=='__main__':unittest.main()
