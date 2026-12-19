"""Private durable upload queue in the existing knowledge service.

A single worker processes immutable incoming originals outside HTTP handlers.
The original survives extraction failures. No publication, provider or accounting.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import secrets
import stat
from stat import S_ISREG
import subprocess
import sys
import tempfile
import threading

import document_intake as intake
from catalogue import NAVIGATION_GROUPS

JOB = re.compile(r'[a-f0-9]{32}\Z')
COLLECTION = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}\Z')
MAX_UPLOAD = 5 * 1024 * 1024
MAX_REPLY = 240_000
MAX_INDEXED_REPLY = 480_000
MAX_DOCUMENT_REPLY = 24 * 1024 * 1024
# Historical uploads and retained originals are not subject to the new admission cap.
MAX_RETAINED_ORIGINAL = 16 * 1024 * 1024
MAX_JOBS = 200
PROCESS_TIMEOUT = 120
SNAPSHOT = re.compile(r'[a-f0-9]{64}\Z')
REVISION = re.compile(r'R-[a-f0-9]{32}\Z')


def check(ok, reason='Invalid upload'):
    if not ok:
        raise ValueError(reason)



def passage_display_label(locator, printed=None):
    label = printed or locator
    if re.fullmatch(r'(?:document|(?:supplement|span|unassigned)-[0-9]+|review-[a-f0-9]{16}|article-[\w.-]+-context-[0-9]+)(?:-review-[0-9]+)?', label):
        return None
    return re.sub(r'-review-[1-9][0-9]*$', '', label) if printed is None else label


def job_id(value):
    check(type(value) is str and JOB.fullmatch(value))
    return value


def metadata(value):
    fields = {'id','actor','title','collection','processing','kind','filename'}
    check(type(value) is dict and set(value) in (fields, fields | {'edition_of'}))
    if 'edition_of' in value:
        check(type(value['edition_of']) is str and REVISION.fullmatch(value['edition_of']), 'Invalid predecessor edition')
    job_id(value['id'])
    check(type(value['actor']) is int and 0 < value['actor'] <= 2**53)
    title = value['title']
    check(type(title) is str and title == title.strip() and 0 < len(title) <= 200 and
          not any(ord(c)<32 or 127<=ord(c)<=159 for c in title))
    check(type(value['collection']) is str and COLLECTION.fullmatch(value['collection']) and
          not value['collection'].startswith('synthetic-'))
    check(value['kind'] in ('.pdf','.txt','.md') and value['processing'] in ('whole','structured') and
          (value['processing'] != 'structured' or value['kind'] == '.pdf'))
    filename=value['filename']
    check(type(filename) is str and 0 < len(filename) <= 200 and filename==Path(filename).name and '\\' not in filename and
          not any(ord(c)<32 or 127<=ord(c)<=159 for c in filename) and Path(filename).suffix.lower()==value['kind'])
    return value


def source_ancestors(cat, allowed, parts):
    first = parts[0]
    key = first.citation_id
    parent = cat._structural_parent(parts, allowed)
    parent_carrier = next((p for p in cat._group_index.get(parent, ()) if p.citation_id in allowed), None)
    parent_id = 'parent/' + parent_carrier.citation_id if parent_carrier else None
    ancestors = [[first.revision, first.title]]
    # Merge consecutive spans of one heading (e.g. designator and subtitle).
    # Structural identity comes from the original carrier and range.
    for heading in cat.structure.governing_path(key, allowed, parent):
        carrier = allowed[heading.carrier]
        is_parent = (carrier.revision, carrier.group) == parent and heading in cat.structure.direct_titles.get(parent, ())
        identity = parent_id if is_parent else f'{heading.carrier}/{heading.start}'
        if ancestors[-1][0] == identity:
            ancestors[-1][1] += ' — ' + heading.text
        else:
            ancestors.append([identity, heading.text])
    if parent_carrier and not any(node[0] == parent_id for node in ancestors):
        # Some reviewed structural headings have no displayable title span.
        ancestors.append([parent_id, parent_carrier.label or parent_carrier.locator])
    return ancestors


def source_tree_page(cat, allowed, groups, sources, offset):
    """Project the existing verified structural paths into bounded picker pages."""
    check(type(offset) is int and offset >= 0)
    entries = sorted((groups[key][0] for key in groups if key in sources),
                     key=lambda p: (p.title.casefold(), p.revision, p.chars or (p.first_line, p.last_line)))
    check(offset <= len(entries))
    rows = []
    size = 0
    for first in entries[offset:offset + 160]:
        key = first.citation_id
        ancestors = source_ancestors(cat, allowed, groups[key])
        row = [key, sources[key][1], sources[key][2], ancestors]
        size += len(json.dumps(row, ensure_ascii=True)) + 1
        if size > 160_000 and rows:
            break
        rows.append(row)
    following = offset + len(rows)
    return {'tree': rows, 'next_offset': following if following < len(entries) else None}


def checked_scope(value, *, retained=False):
    """Reviewed collection criteria, bound to the current trusted UI schema.

    Existing document revisions remain immutable. Their empty document predicate
    inherits this collection gate; it is never evidence of universal applicability.
    """
    check(type(value) is dict and set(value) == {'context_revision','dimensions','applicability'},
          'Reviewed collection scope required')
    revision = value['context_revision']
    check(type(revision) is str and re.fullmatch(r'[a-f0-9]{64}', revision),
          'Invalid context revision')
    dimensions = value['dimensions']
    check(type(dimensions) is dict and len(dimensions) <= 6, 'Invalid scope dimensions')
    normalized = {}
    for key, options in dimensions.items():
        check(type(key) is str and COLLECTION.fullmatch(key) and type(options) is list
              and 1 <= len(options) <= 24 and all(type(v) is str and COLLECTION.fullmatch(v) for v in options)
              and len(options) == len(set(options)), 'Invalid scope dimension')
        normalized[key] = sorted(options)
    dimensions = dict(sorted(normalized.items()))
    applicability = value['applicability']
    if not retained:
        check(dimensions == {} and applicability == {}, 'Retired organization applicability is unsupported')
    check(type(applicability) is dict and set(applicability) <= set(dimensions)
          and (bool(applicability) or not dimensions or retained), 'Choose the applicable circumstances')
    criteria = {}
    for key, options in applicability.items():
        check(type(options) is list and 1 <= len(options) <= 24
              and all(type(v) is str for v in options) and len(options) == len(set(options))
              and set(options) <= set(dimensions[key]), 'Invalid applicability choice')
        criteria[key] = sorted(options)
    return {'context_revision':revision, 'dimensions':dimensions,
            'applicability':dict(sorted(criteria.items()))}


def valid_upload(meta, data):
    check(type(data) is bytes and 0 < len(data) <= MAX_UPLOAD)
    pdf = meta['kind'] == '.pdf'
    check(pdf == data.startswith(b'%PDF-'))
    if not pdf:
        check(len(data) <= intake.MAX_TEXT)
        normalized = data.replace(b'\r\n',b'\n').replace(b'\r',b'\n')
        check(bool(normalized.strip()))
        intake.source_lines(normalized)


def save_status(path, status, *, filename="status.json"):
    prefix = '.publication-selector-' if filename == 'published.json' else '.status-'
    fd, name = tempfile.mkstemp(prefix=prefix, dir=path)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(json.dumps(status, ensure_ascii=False).encode('utf-8')); f.flush(); os.fsync(f.fileno())
        os.replace(name,path/filename)
    finally:
        if os.path.exists(name): os.unlink(name)


def whole_pdf(source):
    """Extraction only, same backend as Contract Chunker; no normalization of numbers."""
    from pypdf import PdfReader
    reader = PdfReader(source, strict=False)
    check(not reader.is_encrypted, 'Encrypted PDF')
    count = len(reader.pages)
    check(1 <= count <= intake.MAX_PAGES, 'Page limit exceeded')
    data = bytearray()
    for i,page in enumerate(reader.pages,1):
        text=(page.extract_text() or '').replace('\r\n','\n').replace('\r','\n')
        # A source-supplied marker must not counterfeit our page map.
        check(not any(intake.PAGE_MARKER.fullmatch(line.strip()) for line in text.splitlines()), 'Ambiguous page marker')
        data.extend(f'<!-- Page {i} -->\n'.encode()); data.extend(text.encode('utf-8'))
        if not text.endswith('\n'): data.extend(b'\n')
        check(len(data)<=intake.MAX_TEXT, 'Extracted text limit exceeded')
    result=bytes(data)
    intake.chunker_pages(result)
    return result


def structured_pdf(source, output, chunker):
    import pypdf
    check(pypdf.__version__==intake.CHUNKER_PYPDF_VERSION, 'Structured extraction requires reviewed pypdf version')
    script = intake.read_file(chunker, intake.MAX_TEXT)
    digest = intake.hash_bytes(script)
    script_copy = output/'contract_chunker.py'
    intake.write_file(script_copy, script)
    provenance = {'revision':None,'sha256':digest,'extractor':'pypdf',
                  'pypdf_version':pypdf.__version__,'folio_lines':None}
    if digest not in intake.CHUNKER_SOURCES:
        # Retain the CLI import path for configured exporters with the pypdf flag.
        subprocess.run([sys.executable,'-B',str(script_copy),str(source),'--out',str(output),
                        '--paragraph-files','--extractor','pypdf'],
                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       timeout=PROCESS_TIMEOUT-5,check=True)
        return provenance

    # Run the reviewed bytes in the bounded worker. Use the public exporter API
    # and retain its positional folio data before it becomes a human report.
    api = runpy.run_path(str(script_copy))
    pages = api['extract_pypdf_pages'](source,'auto')
    check(1<=len(pages)<=intake.MAX_PAGES, 'Page limit exceeded')
    folios, first, size = [], 1, 0
    for number,page in enumerate(pages,1):
        text = api['normalize_newlines'](page.text)
        check(not any(intake.PAGE_MARKER.fullmatch(line.strip()) for line in text.split('\n')), 'Ambiguous page marker')
        size += len(text.encode('utf-8')) + len(f'<!-- Page {number} -->\n\n\n\n')
        check(size<=intake.MAX_TEXT, 'Extracted text limit exceeded')
        folios.extend(first+2+n for n in page.folio_lines)
        first += text.count('\n')+4
    extracted = api['Source'](pages)
    data = extracted.markdown.encode('utf-8')
    check(len(data)<=intake.MAX_TEXT, 'Extracted text limit exceeded')
    intake.chunker_pages(data,folios)
    records = api['build_records'](extracted,api['find_sections'](extracted),source.name,True,12000,201)
    api['write_indexes'](output,records)
    intake.write_file(output/'00_full_extracted.md',data)
    revision = intake.CHUNKER_REVISION if digest == intake.CHUNKER_SHA256 else intake.CHUNKER_BASELINE
    return {**provenance,'revision':revision,'folio_lines':folios}


def process(root, job, chunker):
    """Child process; reads one fixed job and creates one private draft."""
    binding=intake.load_json(job/'meta.json')
    meta=metadata(binding['metadata'])
    source=job/('upload'+meta['kind'])
    expected=binding['sha256']
    check(intake.hash_bytes(intake.read_file(source, MAX_RETAINED_ORIGINAL)) == expected, 'Original changed')
    revision='R-'+meta['id']
    kwargs={}
    temp=None
    try:
        if meta['processing']=='structured':
            temp=Path(tempfile.mkdtemp(prefix='.chunks-', dir=job))
            kwargs['provenance']=structured_pdf(source,temp,chunker)
            kwargs['chunks']=temp
        else:
            kwargs['whole']=True
            if meta['kind']=='.pdf': kwargs['extracted_pdf']=whole_pdf(source)
        summary=intake.draft(root,source,binding.get('document','D-'+meta['id']),revision,meta['title'],meta['collection'],
                             'normative',None,**kwargs)
        return summary
    finally:
        if temp is not None: shutil.rmtree(temp)


def splittable_context(p, source):
    # Do not change numbered clauses (an exact locator search could miss a
    # continuation), or split a deliberate whole-document upload.
    return ('chars' not in p and 'chunker_index_sha256' in source and re.fullmatch(
        r'(?:unassigned-[0-9]+|article-[0-9]+[A-Z]?-context-[0-9]+)(?:-review-[0-9]+)?',
        p['locator'],re.I) is not None)


def split_context_ranges(passages, lines, pages, source):
    """Split only generated oversized context; keep the original text and IDs.

    Prefer page ends, then blank-line breaks, then complete lines. No text
    is rewritten. Blank-only ranges need no evidence passage, but remain in
    source.md. If a substantive line alone exceeds the cap, refuse the edit.
    """
    page_ends={p['lines'][1] for p in pages}
    used={p['locator'].casefold() for p in passages}
    result=[]; changed=0
    for p in passages:
        if not (intake.oversized_passage(p,lines) and splittable_context(p,source)):
            result.append(p);continue
        a,b=p['lines'];start=a;part=0;seq=2;changed+=1
        while start<=b:
            size=0;end=start-1;last_page=None;last_blank=None;has_text=False
            for n in range(start,min(b,start+200)+1):
                line=lines[n-1]
                if size+len(line)>12000:break
                size+=len(line);end=n
                has_text=has_text or intake.substantive(line,True)
                if has_text:
                    if n in page_ends:last_page=n
                    if not line.strip():last_blank=n
            check(end>=start,'A source line exceeds the passage limit; review extraction')
            if end<b:
                end=last_page or last_blank or end
            if any(intake.substantive(line,True) for line in lines[start-1:end]):
                if part==0:label=p['locator']
                else:
                    while True:
                        suffix=f'-part-{seq}';seq+=1
                        label=p['locator'][:96-len(suffix)]+suffix
                        if label.casefold() not in used:break
                    used.add(label.casefold())
                result.append({'locator':label,'lines':[start,end],'references':[]})
                part+=1
            start=end+1
        check(part>0,'No substantive text in split range')
    check(changed>0,'No automatically splittable oversized context')
    check(len(result)<=intake.MAX_PASSAGES,'Automatic split exceeds passage count limit')
    return result


def inline_split(extraction, start, end):
    if end-start<=12000:
        return None
    first,last = intake.span_lines(extraction.offsets,start,end)
    for line in range(first,last+1):
        left = max(start,extraction.offsets[line-1])
        right = min(end,extraction.offsets[line])
        if right-left<=12000 or not extraction.substantive(left,right):
            continue
        limit = left+12000
        # Prefer whitespace near the limit, with an exact span cut as the fallback.
        cut = next((i for i in range(limit,limit-200,-1)
                    if extraction.text[i-1].isspace()),limit)
        if extraction.substantive(left,cut) and extraction.substantive(cut,right):
            return cut
    return None


def matched_excerpt(complete, needle, limit):
    folded = complete.casefold()
    pos = folded.find(needle) if needle else -1
    if pos<0 or len(complete)<=limit:
        return complete[:limit]
    end = pos+len(needle)
    if len(folded)!=len(complete):
        size = 0
        for index, char in enumerate(complete):
            size += len(char.casefold())
            if size>pos:
                start = index
                break
        for index in range(start+1,len(complete)+1):
            if size>=end:
                break
            size += len(complete[index].casefold())
        pos,end = start,index
    left = max(0,min(pos-(limit-(end-pos))//2,len(complete)-limit))
    return complete[left:left+limit]


def edit_span(passages, index, change, extraction):
    passage = passages[index]
    operation = change['op']
    if operation == 'rename':
        label = intake.printed_label(change['locator']) if change['locator'] else None
        for item in passages:
            if item['group']==passage['group']:
                item['label'] = label
        return
    start, end = passage['chars']
    if operation == 'split':
        after = change['after']
        first, last = passage['lines']
        if after==0:
            cut = inline_split(extraction,start,end)
            check(cut is not None, 'Select a valid line boundary')
        else:
            check(type(after) is int and first<=after<last, 'Split must be inside passage')
            cut = extraction.offsets[after]
        label = intake.printed_label(change['locator']) if change['locator'] else None
        passage.update(chars=[start,cut],lines=intake.span_lines(extraction.offsets,start,cut))
        identity = 'review-'+secrets.token_hex(8)
        kind = passage['group'].rsplit('-', 1)[0]
        group = f'{kind}-{cut}' if passage['group'].startswith(NAVIGATION_GROUPS) else 'review-'+secrets.token_hex(8)
        passages.insert(index+1,{'locator':identity,'label':label,'group':group,
                                 'chars':[cut,end],'lines':intake.span_lines(extraction.offsets,cut,end),
                                 'references':list(passage['references'])})
        return
    check(index+1<len(passages),'No next passage')
    check(passage['group'].startswith(NAVIGATION_GROUPS) ==
          passages[index+1]['group'].startswith(NAVIGATION_GROUPS),
          'Navigation and operative passages must remain separate')
    following = passages.pop(index+1)
    end = following['chars'][1]
    passage.update(chars=[start,end],lines=intake.span_lines(extraction.offsets,start,end))
    identity, removed = passage['locator'], following['locator']
    if any(identity in p['references'] or removed in p['references'] for p in passages if p is not passage):
        passage['references'] = []
    else:
        passage['references'] = [ref for ref in passage['references'] if ref!=removed]
    for item in passages:
        if removed in item['references']:
            item['references'] = list(dict.fromkeys(identity if ref == removed else ref for ref in item['references']))


class StaleReview(ValueError):
    pass


class CorrectionRefused(ValueError):
    pass


class DraftDeletionRefused(ValueError):
    pass


class Queue:
    def __init__(self, root, chunker, *, request_only=False, owner_fd=None):
        self.root=intake.private_dir(root)
        self.jobs=intake.private_dir(self.root/'jobs',create=True)
        self.chunker=Path(chunker).absolute()
        self.lock=threading.Lock()
        # Request-only processes may share the queue with one extraction worker.
        # The worker lock is retained for its lifetime; short state operations
        # also use a shared filesystem lock across HTTP and CLI processes.
        self.owner=None
        if not request_only:
            self.owner = intake.open_workspace_lock(self.root, '.worker.lock') if owner_fd is None else owner_fd
            try:
                if owner_fd is not None:
                    check(os.path.samestat(os.fstat(owner_fd), (self.root / '.worker.lock').lstat()),
                          'Worker lock identity changed')
                fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BaseException:
                os.close(self.owner)
                raise

    @contextmanager
    def _locked(self, *, removing=False):
        with self.lock, intake.workspace_state_lock(self.root):
            for path in self.root.iterdir():
                match = intake.DELETION_STAGE.fullmatch(path.name)
                if match:
                    if (path/'publication.json').exists():
                        check(removing, 'Finish the pending published document deletion first')
                    else:
                        self._finish_deletion(match[1], intake.private_dir(path))
            yield

    def close(self):
        if self.owner is not None:
            os.close(self.owner); self.owner=None

    def path(self, ident):
        return self.jobs/job_id(ident)

    def submit(self, value, data):
        meta=metadata(value);valid_upload(meta,data)
        target=self.path(meta['id']); binding={'metadata':meta,'sha256':intake.hash_bytes(data)}
        with self._locked():
            if target.exists():
                previous = intake.load_json(target/'meta.json')
                previous.pop('instance', None)
                previous.pop('document', None)
                check(previous==binding,'Upload ID already used')
                return self.status(meta['id'])
            if 'edition_of' in meta:
                history, pending = self._publication_state()
                check(bool(history) and pending is None, 'Complete publication recovery before uploading an edition')
                _, manifest, _, _ = self._published_snapshot(history[-1])
                predecessor = self._edition_tip(manifest, meta['edition_of'], meta['collection'])
                binding['document'] = predecessor['document']
            check(len(list(self.jobs.iterdir()))<MAX_JOBS,'Private upload queue full')
            temp=Path(tempfile.mkdtemp(prefix='.incoming-',dir=self.jobs))
            try:
                intake.write_file(temp/('upload'+meta['kind']),data)
                intake.write_json(temp/'meta.json',{**binding,'instance':secrets.token_hex(32)})
                save_status(temp,{'state':'queued','summary':None,'message':None})
                temp.rename(target)
            finally:
                if temp.exists(): shutil.rmtree(temp)
        return self.status(meta['id'])

    def status(self, ident):
        job=intake.private_dir(self.path(ident))
        meta=metadata(intake.load_json(job/'meta.json')['metadata'])
        return {**meta,**intake.load_json(job/'status.json')}

    def draft_page(self, page):
        check(type(page) is int and 1 <= page <= 100000)
        with self._locked():
            paths = sorted((p for p in self.jobs.iterdir() if JOB.fullmatch(p.name)),
                           key=lambda path: path.name)
            size = 20
            revisions = self._published_revisions()
            rows = []
            for path in paths[(page - 1) * size:page * size]:
                try:
                    rows.append({**self.status(path.name), 'published': 'R-' + path.name in revisions})
                except (OSError, ValueError, KeyError, TypeError):
                    rows.append({'id': path.name, 'state': 'unavailable'})
            return {'jobs': rows, 'total': len(paths), 'page_size': size}

    def library_collections(self, manifest):
        """Check stored namespace IDs without retagging drafts or publications."""
        ids = {entry['id'] for entry in manifest.get('collections', [])}
        for path in self.jobs.iterdir():
            if not JOB.fullmatch(path.name):
                continue
            job = self.status(path.name)
            ids.add(job['collection'])
            review = self.root / ('R-'+path.name) / 'review.json'
            if review.exists():
                ids.update(intake.load_json(review)['collections'])
        return sorted(ids)

    def library_page(self, page, collection):
        check(type(page) is int and 1 <= page <= 100000)
        history = self._publications()
        if not history:
            return {'documents': [], 'total': 0, 'page_size': 20}
        directory, manifest, _, _ = self._published_snapshot(history[-1])
        policy = self._scope_policy(directory, manifest)
        if (not policy or collection not in {row['id'] for row in policy['collections']}
                or any(row['applicability'] for row in manifest['collections'] + manifest['documents'])):
            return {'documents': [], 'total': 0, 'page_size': 20}
        replacements = {edge['predecessor']: edge['effective_from'] for edge in manifest.get('document_replacements', [])}
        documents = [dict({key: row[key] for key in
                           ('document','revision','title','effective_from','effective_to')},
                          replaced_on=replacements.get(row['revision'],row.get('edition_before')), snapshot=history[-1])
                     for row in manifest['documents'] if row['state']=='published' and 'member' in row['audiences']
                     and collection in row['collections']]
        documents.sort(key=lambda row: (row['title'].casefold(), row['effective_from'] or '', row['revision']))
        check(self._still_published(history[-1]), 'Active publication changed')
        return {'documents': documents[(page - 1) * 20:page * 20], 'total': len(documents), 'page_size': 20}

    def library_original(self, collection, snapshot, revision):
        history = self._publications()
        check(history and history[-1] == snapshot and REVISION.fullmatch(revision), 'Library changed')
        directory, manifest, sources, _ = self._published_snapshot(snapshot)
        policy = self._scope_policy(directory, manifest)
        check(policy and collection in {row['id'] for row in policy['collections']}
              and not any(row['applicability'] for row in manifest['collections'] + manifest['documents']))
        document = next((row for row in manifest['documents'] if row['revision'] == revision), None)
        check(document and document['state'] == 'published' and 'member' in document['audiences']
              and collection in document['collections'])
        source = sources[revision]
        raw = self._verify_original(directory, source)
        check(self._still_published(snapshot), 'Active publication changed')
        return {'sha256':source['original_sha256'],'bytes':len(raw),'extension':Path(source['original']).suffix}, raw

    @staticmethod
    def _edition_tips(manifest):
        replaced = {edge['predecessor'] for edge in manifest.get('document_replacements', [])}
        replaced.update(doc['revision'] for doc in manifest['documents'] if 'edition_before' in doc)
        return [doc for doc in manifest['documents'] if doc['revision'] not in replaced
                and REVISION.fullmatch(doc['revision']) and len(doc['collections']) == 1
                and doc['authority'] == 'normative' and doc['state'] == 'published']

    @classmethod
    def _edition_tip(cls, manifest, revision, collection):
        prior = next((doc for doc in cls._edition_tips(manifest)
                      if doc['revision'] == revision and doc['collections'] == [collection]), None)
        check(prior is not None, 'Choose the current edition in the same collection')
        return prior

    def editions(self):
        history, pending = self._publication_state()
        if not history or pending:
            return []
        _, manifest, _, _ = self._published_snapshot(history[-1])
        return [{key: doc[key] for key in ('revision','title','collections')} for doc in self._edition_tips(manifest)]

    @staticmethod
    def _matches_preview_record(snap, digest, record):
        return (record is not None and record['snapshot']==snap.name and
                record['catalogue_sha256']==digest and
                record['source_map_sha256']==intake.hash_bytes(
                    intake.read_file(snap/'source-map.json',intake.MAX_METADATA)))

    def _draft_snapshots(self, ident, document, revision, published=()):
        current = self._preview_record(ident)
        previews = []
        for path in sorted(self.root.iterdir()):
            if not path.name.startswith('snapshot-') or path.name in published:
                continue
            snap = intake.private_dir(path)
            raw = intake.read_file(snap/'catalogue.json', intake.MAX_METADATA)
            manifest = intake.decode_json(raw)
            docs = manifest.get('documents') if type(manifest) is dict else None
            check(type(docs) is list and docs and type(manifest.get('schema_version')) is int and
                  manifest['schema_version'] in (1, 2, 3) and all(type(doc) is dict and all(
                      type(doc.get(key)) is str and intake.ID.fullmatch(doc[key])
                      for key in ('document','revision')) for doc in docs), 'Invalid snapshot catalogue')
            identities = [(doc['document'], doc['revision']) for doc in docs]
            if not any(r == revision for _, r in identities):
                continue
            if identities != [(document, revision)] or not intake.PREVIEW_SNAPSHOT.fullmatch(snap.name):
                raise DraftDeletionRefused('Document is referenced by a snapshot')
            digest = intake.hash_bytes(raw)
            marker = snap/intake.PREVIEW_MARKER
            if marker.exists() or marker.is_symlink():
                private = intake.load_json(marker)=={
                    'snapshot':snap.name,'revision':revision,'catalogue_sha256':digest}
                private = private or self._matches_preview_record(snap, digest, current)
            else:
                # Existing builds only retained an authenticated pointer to the latest preview.
                private = self._matches_preview_record(snap, digest, current)
            if not private:
                raise DraftDeletionRefused('Snapshot cannot be verified as a private preview')
            previews.append(snap)
        return previews

    @staticmethod
    def _review_version(raw, source):
        # A wording-only correction can preserve the saved passage spans.
        if 'flagged_pages' in source:
            raw += source['text_sha256'].encode('ascii')
        return intake.hash_bytes(raw)

    def _delete_version(self, ident, version):
        # Legacy jobs already have a retained upload binding. New admissions add
        # a fresh instance even when a replacement has exactly the same bytes.
        binding = intake.read_file(self.path(ident)/'meta.json', intake.MAX_METADATA)
        return intake.hash_bytes(b'delete-draft\0'+version.encode('ascii')+binding)

    @staticmethod
    def _directory_identity(path):
        stat = intake.private_dir(path).stat()
        return [stat.st_dev, stat.st_ino, stat.st_ctime_ns]

    def _deletion_target(self, path, ident):
        identity = self._directory_identity(path)
        record = ('meta.json' if path.name==ident else 'review.json' if path.name=='R-'+ident
                  else 'catalogue.json')
        digest = intake.hash_bytes(intake.read_file(path/record, intake.MAX_METADATA))
        return [*identity, digest]

    def _finish_deletion(self, ident, stage):
        intent, detached = stage/'intent.json', stage/'detached.json'
        entries = {path.name for path in stage.iterdir()}
        if not entries & {intent.name, detached.name}:
            # An interruption before the intent rename can only leave its
            # temporary metadata file. After cleanup the directory is empty.
            check(all(re.fullmatch(r'\.status-[a-z0-9_]{8}', name) for name in entries),
                  'Deletion stage is missing its intent')
            for name in entries:
                (stage/name).unlink()
            stage.rmdir()
            intake.sync_directory(self.root)
            return

        committed = detached.name in entries
        journal = detached if committed else intent
        targets = intake.load_json(journal)
        revision = 'R-'+ident
        check(type(targets) is dict and {ident, revision} <= targets.keys() and
              all((name in (ident,revision) or intake.PREVIEW_SNAPSHOT.fullmatch(name)) and
                  type(identity) is list and len(identity)==4 and
                  all(type(value) is int and value>=0 for value in identity[:3]) and
                  type(identity[3]) is str and re.fullmatch(r'[a-f0-9]{64}', identity[3])
                  for name, identity in targets.items()) and entries <= targets.keys() | {journal.name},
              'Invalid deletion intent')

        if not committed:
            # Check every identity before resuming any move. The original path
            # is irrelevant once its verified directory has been detached.
            remaining = []
            for name, identity in targets.items():
                if name in entries:
                    check(self._directory_identity(stage/name)[:2]==identity[:2],
                          'Staged deletion target changed')
                    continue
                source = self.path(ident) if name==ident else self.root/name
                check(self._deletion_target(source, ident)==identity, 'Deletion target changed')
                remaining.append(source)
            intake.sync_directory(stage)
            intake.sync_directory(self.root)
            for source in remaining:
                source.rename(stage/source.name)
            for path in (stage, self.jobs, self.root):
                intake.sync_directory(path)
            intent.rename(detached)

        self._clean_publication_stages()
        # Keep the committed intent until every staged directory is gone.
        # A retry after partial cleanup only examines paths inside the stage.
        intake.sync_directory(stage)
        for path in stage.iterdir():
            if path==detached:
                continue
            check(path.name in targets and self._directory_identity(path)[:2]==targets[path.name][:2],
                  'Staged deletion target changed')
            shutil.rmtree(path)
        intake.sync_directory(stage)
        detached.unlink()
        stage.rmdir()
        intake.sync_directory(self.root)

    def delete_draft(self, ident, change):
        check(type(change) is dict and set(change)=={'version','confirm'} and change['confirm'] is True and
              type(change['version']) is str and re.fullmatch(r'[a-f0-9]{64}',change['version']),
              'Draft deletion requires confirmation')
        with self._locked():
            history, pending = self._publication_state()
            if pending or history and 'R-'+ident in self._published_snapshot(history[-1])[2]:
                raise DraftDeletionRefused('A published or pending revision cannot be deleted')
            status = self.status(ident)
            check(status['id']==ident, 'Job identity changed')
            if status['state']!='draft':
                raise DraftDeletionRefused('Only idle drafts can be deleted')
            # Retired sidecars are historical files. Only an explicit predecessor
            # review can certify that the draft with those records may be deleted.
            retired = self.path(ident)/'descriptions.json'
            if retired.exists() or retired.is_symlink():
                raise DraftDeletionRefused('This draft has retired description records. Preserve it with the predecessor backup.')
            revision = 'R-'+ident
            document = intake.load_json(self.path(ident)/'meta.json').get('document','D-'+ident)
            rev = intake.private_dir(self.root/revision)
            raw = intake.read_file(rev/'review.json', intake.MAX_METADATA)
            review = intake.decode_json(raw)
            check(type(review) is dict and review.get('document')==document and review.get('revision')==revision,
                  'Draft identity changed')
            if review.get('state')!='draft':
                raise DraftDeletionRefused('Only unpublished drafts can be deleted')
            source = intake.load_json(rev/'source.json')
            if self._delete_version(ident, self._review_version(raw,source))!=change['version']:
                raise StaleReview('Review changed; refresh before deleting')
            try:
                previews = self._draft_snapshots(ident, document, revision)
            except DraftDeletionRefused:
                raise
            except (OSError, ValueError) as exc:
                raise DraftDeletionRefused('Cannot verify snapshot inventory') from exc
            targets = {path.name:self._deletion_target(path, ident)
                       for path in [self.path(ident), rev, *previews]}
            self._clean_publication_stages()
            stage = self.root/('.deleting-'+ident)
            stage.mkdir(mode=0o700)
            save_status(stage, targets, filename='intent.json')
            self._finish_deletion(ident, stage)
        return {'id':ident,'deleted':True}

    def _draft(self, ident):
        job=self.status(ident);check(job['state']=='draft','Draft not available')
        rev=intake.private_dir(self.root/('R-'+ident))
        source=intake.load_json(rev/'source.json')
        check(source.get('original')=='original'+job['kind'],'Original identity changed')
        raw=intake.read_file(rev/source['original'],MAX_RETAINED_ORIGINAL)
        binding=intake.load_json(self.path(ident)/'meta.json')
        check(intake.hash_bytes(raw)==source['original_sha256']==binding['sha256'],'Original changed')
        data=intake.read_file(rev/'source.md',intake.MAX_TEXT)
        check(intake.hash_bytes(data)==source['text_sha256'],'Extraction changed')
        pdf=job['kind']=='.pdf'
        lines=intake.source_lines(data)
        pages=intake.extraction_pages(data,source) if pdf else [{'page':None,'lines':[1,len(lines)],'blank':False}]
        check(pages==source['pages'],'Page mapping changed')
        if job['processing']=='structured':
            check(intake.hash_bytes(intake.read_file(rev/'contract_chunks.jsonl',intake.MAX_INDEX))==source['chunker_index_sha256'],'Chunk index changed')
        else:check(source.get('processing')=='whole','Processing mode changed')
        review_bytes=intake.read_file(rev/'review.json',intake.MAX_METADATA)
        review=intake.decode_json(review_bytes)
        extraction = intake.span_extraction(data,source,pages) if source.get('span_format') else None
        self._check_review(ident,review,lines,pages,pdf,extraction=extraction,document=binding.get('document'), flags=intake.flagged_pages(source))
        return rev,source,raw,lines,pages,review,self._review_version(review_bytes,source)

    @staticmethod
    def _check_review(ident, review, lines, pages, pdf, *, extraction=None, document=None, flags=None):
        check(type(review) is dict and set(review)-{'correction_base'}==set('document revision title collections audiences applicability state authority effective_from effective_to passages reviewed_blank_pages'.split()),'Invalid review')
        document = document if document is not None else 'D-'+ident
        check(intake.identifier(document) == review['document'] and review['revision']=='R-'+ident and review['state']=='draft' and review['audiences']==['member'] and review['applicability']=={},'Draft metadata boundary changed')
        if 'correction_base' in review:
            check(type(review['correction_base']) is str and SNAPSHOT.fullmatch(review['correction_base']), 'Invalid correction binding')
        if flags is None:
            flags = [p['page'] for p in pages if p['blank']]
        title=review['title'];coll=review['collections']
        check(type(title) is str and title==title.strip() and 0<len(title)<=200 and len(title.encode('utf-8'))<=200 and not any(ord(c)<32 or 127<=ord(c)<=159 for c in title),'Invalid title')
        check(type(coll) is list and len(coll)==1 and type(coll[0]) is str and COLLECTION.fullmatch(coll[0]) and not coll[0].startswith('synthetic-'),'Invalid proposed collection')
        check(review['authority'] in ('normative','interpretive'),'Invalid authority')
        from datetime import date
        dates=[]
        for key in ('effective_from','effective_to'):
            value=review[key]
            if value is not None:
                check(type(value) is str and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',value),'Invalid effective date')
                check(date.fromisoformat(value).isoformat()==value,'Invalid effective date')
            dates.append(value)
        check(None in dates or dates[0]<=dates[1],'End date precedes start date')
        blanks=review['reviewed_blank_pages']
        check(type(blanks) is list and all(type(v) is int for v in blanks) and blanks==sorted(set(blanks)) and set(blanks)<=set(flags),'Invalid blank-page acknowledgement')
        passages=review['passages']
        if extraction is not None:
            intake.checked_span_passages(passages,extraction,review['revision'])
            return
        check(type(passages) is list and 1<=len(passages)<=intake.MAX_PASSAGES,'Invalid passage count')
        last=0;used=set()
        for p in passages:
            check(type(p) is dict and set(p)=={'locator','lines','references'} and p['references']==[],'Invalid passage or references require later review workflow')
            label=intake.identifier(p['locator']).casefold();check(label not in used,'Duplicate locator');used.add(label)
            span=p['lines'];check(type(span) is list and len(span)==2 and all(type(n) is int for n in span),'Invalid line range')
            a,b=span;check(last<a<=b<=len(lines),'Overlapping or invalid line range')
            check(not any(intake.substantive(x,pdf) for x in lines[last:a-1]),'Missing source lines')
            check(any(intake.substantive(x,pdf) for x in lines[a-1:b]),'Empty passage')
            last=b
        check(not any(intake.substantive(x,pdf) for x in lines[last:]),'Missing source lines')

    def original(self, ident):
        with self._locked():
            _,source,raw,_,_,_,_=self._draft(ident)
            return raw,source['original_sha256']

    def review_tree(self, ident, offset):
        from bisect import bisect_left
        from catalogue import Catalogue
        with self._locked():
            directory, _, _, _, pages, review, version = self._draft(ident)
            document, _, _ = intake.reviewed_document(self.root, review['revision'],
                                                       review=review, draft_view=True)
            document['path'] = 'source.md'
            manifest = {'schema_version':1,'synthetic_only':False,'dimensions':{},
                        'collections':[{'id':k,'applicability':{}} for k in document['collections']],
                        'documents':[document],'replacements':[]}
            raw = json.dumps(manifest, ensure_ascii=False).encode()
            cat = Catalogue(directory, intake.hash_bytes(raw), allow_real=True, _draft_manifest=raw)
            groups = cat.occurrence_groups()
            sources = {key: [parts[0].title,
                             passage_display_label(parts[0].locator, parts[0].label) or 'Passage', len(parts)]
                       for key, parts in groups.items()}
            result = source_tree_page(cat, cat.passages, groups, sources, offset)
            ends = [page['lines'][1] for page in pages]
            indices = {p['locator']: i for i,p in enumerate(review['passages'])}
            for row in result['tree']:
                passage = groups[row[0]][0]
                row.extend([bisect_left(ends, passage.first_line)+1, indices[passage.locator]])
            return dict(result, version=version)

    @staticmethod
    def _review_label_locations(directory, pages, passages):
        """Show repeated labels at their saved passage positions."""
        from bisect import bisect_left

        legacy_labels = set()
        if any(re.search(r'-review-[1-9][0-9]*$', passage['locator']) for passage in passages):
            try:
                report = intake.load_json(directory/'chunker-report.json')
                legacy_labels = {label for label in report.get('duplicate_locator_labels', [])
                                 if isinstance(label, str)}
            except (OSError, ValueError, TypeError, AttributeError):
                pass

        occurrences = {}
        entries = []
        for index, passage in enumerate(passages):
            label = passage.get('label')
            if label is None:
                base = re.sub(r'-review-[1-9][0-9]*$', '', passage['locator']).casefold()
                if base not in legacy_labels:
                    continue
                label = base
            if passage_display_label(passage['locator'], passage.get('label')) is None:
                continue
            key = label.casefold()
            group = passage.get('group', passage['locator'])
            groups = occurrences.setdefault(key, set())
            if group not in groups:
                entries.append((key, label, index, passage['lines'][0]))
                groups.add(group)

        repeated = [entry for entry in entries if len(occurrences[entry[0]]) > 1]
        ends = [page['lines'][1] for page in pages]
        return [{'label': label, 'page': bisect_left(ends, line) + 1, 'index': index}
                for _, label, index, line in repeated[:40]], len(repeated) > 40

    def review(self, ident, page):
        with self._locked():
            draft_directory,source,_,lines,pages,review,version=self._draft(ident)
            history, pending = self._publication_state()
            active = history[-1] if history else None
            scope_documents, relationships = [], []
            predecessor = self.status(ident).get('edition_of')
            edition = None
            published = False
            stale_correction = False
            if active:
                _, manifest, sources, _ = self._published_snapshot(active)
                published = review['revision'] in sources
                if published and review.get('correction_base') not in (None,active):
                    retained = next(doc for doc in manifest['documents'] if doc['revision']==review['revision'])
                    stale_correction = self._correction_changed(review,source,retained,sources[review['revision']])
                if predecessor:
                    prior = next((doc for doc in manifest['documents'] if doc['revision'] == predecessor), None)
                    if prior:
                        edition = {'revision':predecessor,'title':prior['title'],
                                   'effective_from':prior['effective_from'],
                                   'current':prior in self._edition_tips(manifest)}
                scope_documents = [{key:document[key] for key in ('revision','title','authority','effective_from')}
                                   for document in manifest['documents']
                                   if review['collections'][0] in document['collections']]
                scope_by_revision = {doc['revision']: doc for doc in manifest['documents']
                                     if review['collections'][0] in doc['collections']}
                for edge in manifest['replacements']:
                    refs = [edge[key].split(':', 1) for key in ('predecessor', 'successor')]
                    if review['revision'] not in {rev for rev, _ in refs} or any(rev not in scope_by_revision for rev, _ in refs):
                        continue
                    descriptions = []
                    for rev, locator in refs:
                        from bisect import bisect_left
                        doc = scope_by_revision[rev]
                        part = next(part for part in doc['passages'] if part['locator'] == locator)
                        ends = [entry['lines'][1] for entry in sources[rev]['pages']]
                        descriptions.append({'title':doc['title'], 'label':passage_display_label(part['locator'], part.get('label')),
                                             'lines':part['lines'], 'pdf':sources[rev]['original'].endswith('.pdf'),
                                             'pages':[bisect_left(ends,n)+1 for n in part['lines']]})
                    relationships.append({'passages':descriptions,'date':edge['effective_from']})
            check(type(page) is int and 1<=page<=len(pages),'Page not available')
            large_ranges = [(i,p) for i,p in enumerate(review['passages']) if intake.oversized_passage(p,lines)]
            locations, more_locations = self._review_label_locations(draft_directory, pages, review['passages'])
            return {'label_locations':locations, 'more_label_locations':more_locations,'version':version,'delete_version':self._delete_version(ident,version),
                'title':review['title'],'collection':review['collections'][0],
                'authority':review['authority'],'effective_from':review['effective_from'],'effective_to':review['effective_to'],
                'page':page,'pages':len(pages),'blank':pages[page-1]['blank'],
                'total_passages':len(review['passages']),
                'oversized':len(large_ranges),
                'splittable_oversized':sum(splittable_context(p,source) for _,p in large_ranges),
                'oversized_ranges':[{'locator':passage_display_label(p['locator'], p.get('label')), 'index':i,
                    'first_page':next(n for n,q in enumerate(pages,1) if q['lines'][1]>=p['lines'][0]),
                    'last_page':next(n for n,q in reversed(list(enumerate(pages,1))) if q['lines'][0]<=p['lines'][1])}
                    for i,p in large_ranges[:20]],
                'blank_pages':intake.flagged_pages(source),
                'correction_base':review.get('correction_base'),'stale_correction':stale_correction,
                'published':published, 'publication_pending':pending is not None,
                'edition_of':edition,
                'active_snapshot':active,
                'scope_documents':scope_documents, 'relationships':relationships}

    def document_view(self, ident, request):
        """Project saved passage spans for the private document viewer."""
        from bisect import bisect_left

        revision = 'R-' + job_id(ident)
        check(type(request) is dict and set(request)-{'correction_base'} == {'snapshot', 'collection', 'page', 'focus', 'query', 'mode'})
        snapshot, collection, page, focus, query, mode = (request[k] for k in
            ('snapshot', 'collection', 'page', 'focus', 'query', 'mode'))
        check(type(page) is int and 1 <= page <= intake.MAX_PAGES and
              (focus is None or type(focus) is int and 0 <= focus < intake.MAX_PASSAGES) and
              type(query) is str and len(query) <= 160 and mode in ('text', 'passages', 'selection', 'sequence'))
        with self._locked():
            history, _ = self._publication_state()
            active = history[-1] if history else None
            replaced_on = None
            if snapshot is not None:
                check(active and (snapshot == '' or active == snapshot), 'Publication changed')
                directory, manifest, sources, _ = self._published_snapshot(active)
                document = next((doc for doc in manifest['documents'] if doc['revision'] == revision and
                                 doc['state'] == 'published' and collection in doc['collections']), None)
                check(document is not None, 'Published document unavailable')
                source = sources[revision]
                replaced_on = next((edge['effective_from'] for edge in manifest.get('document_replacements', [])
                                    if edge['predecessor']==revision), document.get('edition_before'))
                data = intake.read_file(directory/document['path'], intake.MAX_TEXT)
                check(intake.hash_bytes(data) == document['sha256'] == source['text_sha256'], 'Extraction changed')
                lines, pages, version = intake.source_lines(data), source['pages'], None
            else:
                _, source, _, lines, pages, document, version = self._draft(ident)
                if active and revision in self._published_snapshot(active)[2]:
                    check(request.get('correction_base')==document.get('correction_base')==active,
                          'Use the published document or start corrections')
                check(collection in document['collections'], 'Draft unavailable')
            check(page <= len(pages), 'Page not available')
            first, last = pages[page-1]['lines']
            output = {'first_line':first, 'title': document['title'], 'authority':document['authority'],
                      'effective_from':document['effective_from'], 'effective_to':document['effective_to'],
                      'pdf': source['original'].endswith('.pdf'), 'pages':len(pages), 'page':page,
                      'snapshot':active, 'version':version, 'total_passages':len(document['passages']),
                      'blank':page in intake.flagged_pages(source), 'replaced_on':replaced_on, 'corrected':'flagged_pages' in source}
            if mode == 'text':
                content = ''.join(lines[first-1:last])
                return dict(output, text=content[:12000], truncated=len(content)>12000)

            extraction = intake.span_extraction(''.join(lines).encode('utf-8'), source, pages)
            ends = [entry['lines'][1] for entry in pages]
            rows = []
            needle = query.strip().casefold()
            if mode=='sequence':
                focus = min(focus if focus is not None else 0,len(document['passages'])-1)
                selected = None
                matches = [i for i,p in enumerate(document['passages']) if needle and
                           (needle in (passage_display_label(p['locator'],p.get('label')) or '').casefold() or
                            needle in extraction.text[slice(*p.get('chars',(extraction.offsets[p['lines'][0]-1],
                                                                            extraction.offsets[p['lines'][1]])))].casefold())]
                position = matches.index(focus) if focus in matches else 0
                offset = position//10*10
                visible = set(matches[offset:offset+10]) | {focus}
                if version is not None and focus+1<len(document['passages']):
                    visible.add(focus+1)
                output.update(matches=len(matches), focus=focus,
                              previous=matches[offset-10] if offset else None,
                              next=matches[offset+10] if offset+10<len(matches) else None)
            for index, part in enumerate(document['passages']):
                start, stop = part['lines']
                label = passage_display_label(part['locator'], part.get('label'))
                a,b = part.get('chars', (extraction.offsets[start-1], extraction.offsets[stop]))
                complete = extraction.text[a:b]
                if mode=='sequence' and index not in visible:
                    continue
                if snapshot is not None and (mode=='sequence' or needle or focus == index or start <= last and stop >= first):
                    check(intake.hash_bytes(complete.encode('utf-8')) == part['sha256'], 'Published passage changed')
                if mode=='sequence':
                    include = True
                elif mode == 'selection' and not needle:
                    include = index == focus or version is not None and focus is not None and index == focus + 1
                elif needle:
                    include = needle in complete.casefold() or needle in (label or '').casefold()
                else:
                    include = start <= last and stop >= first
                if not include:
                    continue
                physical = (extraction.physical_pages(a,b) if 'chars' in part else
                            intake.pages_for_span(lines,pages,start,stop)) if output['pdf'] else []
                page_start = physical[0] if physical else bisect_left(ends,start)+1
                page_end = physical[-1] if physical else bisect_left(ends,stop)+1
                left,right = a,b
                if not needle and mode=='passages' and focus!=index:
                    left = max(a,extraction.offsets[first-1])
                    right = min(b,extraction.offsets[last])
                limit = (len(complete) if index==focus else 550) if mode=='sequence' else (
                    550 if mode=='selection' and index!=focus else 12000 if index==focus else 2400)
                split_page = page if page_start<=page<=page_end else page_start
                split_first,split_last = pages[split_page-1]['lines']
                oversized = version is not None and intake.oversized_passage(part,lines)
                cut = inline_split(extraction,a,b) if oversized and index==focus else None
                row = {'split_page':split_page,'index':index,'id':revision+':'+part['locator'],'label':label,
                             'pages':[page_start,page_end],'lines':[start,stop],
                             'text':matched_excerpt(complete,needle,limit) if needle and (mode!='sequence' or index!=focus) else
                                    extraction.text[left:min(right,left+limit)],
                             'portion':left!=a or right!=b, 'truncated':right-left>limit,
                             'oversized':oversized,
                             'inline_split': [extraction.text[cut-40:cut],extraction.text[cut:cut+40]] if cut else None,
                             'split_lines': [extraction.text[max(a,extraction.offsets[n-1]):min(b,extraction.offsets[n])][:100]
                                             for n in range(max(split_first,start),min(stop,split_last+1,max(split_first,start)+200))]
                                            if mode in ('selection','sequence') and version is not None and index==focus else [],
                             'split_start':max(split_first,start)}
                if mode=='sequence' and index==focus:
                    selected = row
                    if version is not None and not oversized:
                        row['segments'] = [{'page':n,'text':extraction.text[x:y]} for n,x,y in
                                           intake.edit_segments(extraction,source,a,b)]
                else:
                    rows.append(row)
            if mode=='sequence':
                following = next((row for row in rows if row['index']==focus+1),None)
                return dict(output, selected=selected, following=following,
                            passages=[dict(selected,text=matched_excerpt(selected['text'],needle,550),segments=[],split_lines=[],truncated=len(selected['text'])>550) if i==focus else next(row for row in rows if row['index']==i)
                                      for i in matches[offset:offset+10]])
            if mode == 'selection' and not needle:
                return dict(output, passages=rows)
            position = next((i for i,row in enumerate(rows) if row['index']==focus),0)
            offset = position//10*10
            return dict(output, passages=rows[offset:offset+10],
                        previous=rows[offset-10]['index'] if offset else None,
                        next=rows[offset+10]['index'] if offset+10<len(rows) else None)

    def _preview_record(self, ident, version=None):
        path=self.path(ident)/'preview.json'
        if not path.exists():return None
        r=intake.load_json(path)
        check(type(r) is dict and set(r)=={'version','snapshot','catalogue_sha256','source_map_sha256','passages'},'Invalid preview record')
        check(all(type(r[k]) is str and re.fullmatch(r'[a-f0-9]{64}',r[k]) for k in ('version','catalogue_sha256','source_map_sha256')) and
              type(r['snapshot']) is str and intake.PREVIEW_SNAPSHOT.fullmatch(r['snapshot']) and
              type(r['passages']) is int and 1<=r['passages']<=intake.MAX_PASSAGES,'Invalid preview record')
        if version is not None and r['version']!=version:return None
        return r

    def _load_preview(self, ident, record, collection, source):
        from catalogue import Catalogue
        snap=intake.private_dir(self.root/record['snapshot'])
        mapping=intake.read_file(snap/'source-map.json',intake.MAX_METADATA)
        check(intake.hash_bytes(mapping)==record['source_map_sha256'],'Preview source map changed')
        rev='R-'+ident
        expected={**source,'original':rev+'-'+source['original']}
        check(intake.decode_json(mapping)=={rev:expected},'Preview source map does not match draft')
        check(intake.hash_bytes(intake.read_file(snap/expected['original'],MAX_RETAINED_ORIGINAL))==source['original_sha256'],'Preview original changed')
        cat=Catalogue(snap,record['catalogue_sha256'],allow_real=True)
        check(set(cat.collections)=={collection} and len(cat.passages)==record['passages'] and
              all(p.revision==rev and p.file_hash==source['text_sha256'] for p in cat.passages.values()),'Preview catalogue changed')
        return cat

    def _selector(self):
        path = self.root/'published.json'
        try:
            saved = intake.load_json(path)
        except FileNotFoundError:
            return [], None
        pending = None
        if type(saved) is dict:
            check(set(saved) == {'history','pending'}, 'Invalid publication intent')
            saved, pending = saved['history'], saved['pending']
            check(type(pending) is str and SNAPSHOT.fullmatch(pending), 'Invalid publication intent')
        check(type(saved) is list and (saved or pending) and all(type(key) is str and SNAPSHOT.fullmatch(key)
              for key in saved) and len(saved) == len(set(saved)) and pending not in saved, 'Invalid publication history')
        return saved, pending

    def _publication_state(self, *, verify_files=False, legacy=False, allow_deletion=False):
        """Read the selector and its complete committed inventory under one state lock."""
        with intake.workspace_state_lock(self.root):
            return self._read_publication_state(verify_files=verify_files, legacy=legacy, allow_deletion=allow_deletion)

    def _read_publication_state(self, *, verify_files=False, legacy=False, allow_deletion=False):
        from catalogue import Catalogue

        check(allow_deletion or self.published_deletion() is None, 'Published document deletion is pending')
        history, pending = self._selector()
        prefix = 'snapshot-published-'
        retained = {path.name.removeprefix(prefix) for path in self.root.glob(prefix+'*')}
        check(set(history) <= retained <= set(history) | ({pending} if pending else set()),
              'Publication history and retained snapshots disagree')
        previous = None
        verified_originals = set()
        for identity in history + ([pending] if pending in retained else []):
            directory, manifest, sources, digest = self._published_snapshot(identity)
            policy = self._scope_policy(directory, manifest)
            self._check_publication_step(previous, manifest, sources, policy)
            if legacy:
                check(manifest['schema_version'] == 1 and 'previous_snapshot' not in (policy or {}),
                      'publication_schema_unsupported')
            if verify_files:
                Catalogue(directory, digest, allow_real=True)
                for item in manifest['documents']:
                    intake.verify_corrected_source(directory,item,sources[item['revision']])
                for source in sources.values():
                    info = (directory/source['original']).lstat()
                    binding = (info.st_dev, info.st_ino, info.st_ctime_ns, source['original_sha256'])
                    if binding not in verified_originals:
                        self._verify_original(directory, source)
                        verified_originals.add(binding)
            previous = (identity, manifest, sources, policy)
        return history, pending

    @staticmethod
    def _check_publication_step(previous, manifest, sources, policy):
        schema = manifest.get('schema_version')
        check(type(schema) is int and schema in (1, 2, 3)
              and ('document_replacements' in manifest) == (schema in (2, 3)), 'publication_schema_unsupported')
        docs = manifest['documents']
        revisions = {doc['revision'] for doc in docs}
        check(len(revisions) == len(docs) and revisions == set(sources) and all(
              doc['path'] == doc['revision']+'.md'
              and sources[doc['revision']]['text_sha256'] == doc['sha256']
              and sources[doc['revision']]['original'] in {doc['revision']+'-original'+ext
                                                           for ext in ('.txt','.md','.pdf')}
              for doc in docs), 'Published source inventory changed')
        linked = 'previous_snapshot' in (policy or {})
        if linked:
            check(policy['previous_snapshot'] == (previous[0] if previous else None),
                  'Publication predecessor changed')
        if previous is None:
            check(bool(docs) if schema == 3 else len(docs) == 1 and
                  not manifest.get('replacements') and not manifest.get('document_replacements'),
                  'Initial publication is missing')
            return
        _, old, old_sources, old_policy = previous
        before = old['documents']
        changed = [index for index,(left,right) in enumerate(zip(before,docs))
                   if left!=right or old_sources[left['revision']]!=sources.get(left['revision'])]
        if changed and len(docs)==len(before):
            check(len(changed)==1 and linked and schema==old['schema_version'] and
                  all(manifest.get(key)==old.get(key) for key in
                      ('synthetic_only','dimensions','collections','replacements','document_replacements')) and
                  {k:v for k,v in policy.items() if k!='previous_snapshot'}==
                  {k:v for k,v in (old_policy or {}).items() if k!='previous_snapshot'},
                  'Extraction correction changed the publication scope')
            index, = changed
            Queue._check_correction(old, before[index], docs[index], old_sources, sources)
            return
        check(len(before) <= len(docs) <= len(before)+1 and docs[:len(before)] == before
              and all(sources[key] == old_sources[key] for key in old_sources)
              and schema >= old['schema_version']
              and ('previous_snapshot' not in (old_policy or {}) or linked)
              and {c['id'] for c in old['collections']} <= {c['id'] for c in manifest['collections']},
              'Publication history is out of order or retained revisions changed')
        for key in ('replacements','document_replacements'):
            old_edges, edges = old.get(key, []), manifest.get(key, [])
            check(edges[:len(old_edges)] == old_edges, 'An established replacement changed')
            if len(docs) > len(before) or key == 'document_replacements':
                check(all(len(docs) > len(before) and edge['successor'].split(':', 1)[0] == docs[-1]['revision']
                          for edge in edges[len(old_edges):]), 'Replacement successor is outside this publication')

    @staticmethod
    def _check_correction(manifest, before, after, old_sources, sources):
        revision = before['revision']
        fields = {'sha256','passages'}
        check({k:v for k,v in before.items() if k not in fields}==
              {k:v for k,v in after.items() if k not in fields}, 'Correction changes edition metadata')
        old, new = old_sources[revision], sources[revision]
        check(old['original']==new['original'] and old['original_sha256']==new['original_sha256'] and
              [p['page'] for p in old['pages']]==[p['page'] for p in new['pages']],
              'Correction changes the original or its physical page inventory')
        protected = {edge[side] for edge in manifest['replacements'] for side in ('predecessor','successor')}
        protected.update(ref for doc in manifest['documents'] if doc['revision']!=revision
                         for part in doc['passages'] for ref in part['references'])
        def cutoffs(doc):
            return {p['locator']:p['replaced_before'] for p in doc['passages'] if 'replaced_before' in p}
        if cutoffs(before)!=cutoffs(after):
            raise CorrectionRefused('linked_passage')
        parts = {part['locator']:part for part in after['passages']}
        for part in before['passages']:
            if revision+':'+part['locator'] in protected or 'replaced_before' in part:
                newer = parts.get(part['locator'], {})
                if part['sha256']!=newer.get('sha256') or part.get('replaced_before')!=newer.get('replaced_before'):
                    raise CorrectionRefused('linked_passage')

    @staticmethod
    def _without_revision(manifest, sources, revision):
        """Remove one revision and preserve the existing limits on surviving text."""
        from copy import deepcopy

        check(revision in sources, 'Document is no longer published')
        result = deepcopy(manifest)
        result['schema_version'] = 3
        docs = {doc['revision']:doc for doc in result['documents'] if doc['revision'] != revision}
        passages = {rev+':'+part['locator']:part for rev,doc in docs.items() for part in doc['passages']}
        for part in passages.values():
            part['references'] = [key for key in part['references'] if not key.startswith(revision+':')]
        edges = []
        for edge in result['replacements']:
            old, new = edge['predecessor'], edge['successor']
            if old not in passages:
                continue
            if new not in passages:
                cutoff = edge['effective_from']
                passages[old]['replaced_before'] = min(cutoff, passages[old].get('replaced_before', cutoff))
            else:
                edges.append(edge)
        result['replacements'] = edges
        editions = []
        for edge in result.get('document_replacements', []):
            old, new, at = (edge[key] for key in ('predecessor','successor','effective_from'))
            if old == revision:
                docs[new]['edition_from'] = at
            elif new == revision:
                docs[old]['edition_before'] = at
            else:
                editions.append(edge)
        result['document_replacements'] = editions
        result['documents'] = list(docs.values())
        return result, {key:value for key,value in sources.items() if key != revision}

    def published_deletion(self):
        """Return the one in-progress published deletion, if any."""
        matches = [match[1] for path in self.root.iterdir()
                   if (match := intake.DELETION_STAGE.fullmatch(path.name))
                   and (path/'publication.json').exists()]
        check(len(matches) <= 1, 'Multiple unfinished published removals')
        return matches[0] if matches else None

    @staticmethod
    def _purge_entry(path):
        entry = path.lstat()
        check(entry.st_uid == os.getuid() and not path.is_symlink() and not entry.st_mode & 0o077,
              'Unverified document storage entry')
        if path.is_dir():
            intake.private_dir(path)
        else:
            check(S_ISREG(entry.st_mode) and entry.st_nlink == 1, 'Unverified document storage file')
        return [entry.st_dev, entry.st_ino]

    def _published_purge_paths(self, ident, history, document):
        snapshots = ['snapshot-published-'+item for item in history]
        revision = 'R-'+ident
        paths = [self.root/name for name in snapshots]
        paths += self._draft_snapshots(ident, document, revision, snapshots)
        for path in (self.root/revision, self.path(ident)):
            if path.exists() or path.is_symlink():
                paths.append(path)
        from embedding_index_jobs import STATUS
        status = self.root/STATUS
        if status.exists() or status.is_symlink():
            paths.append(status)
        indexes = intake.private_dir(self.root.parent/'indexes')
        for entry in indexes.iterdir():
            # All installation indexes bind to a publication. Every old
            # snapshot is being retired, so none of these indexes can be reused.
            check(re.fullmatch(r'(?:[a-f0-9]{64}-[a-f0-9]{64}(?:-contextual-v[12])?\.bin|\.index-[a-z0-9_]{8})',
                               entry.name), 'Unverified index storage entry')
            paths.append(entry)
        return paths

    def _stage_document_removal(self, ident, collection, expected):
        history, pending = self._publication_state(verify_files=True)
        check(history and history[-1] == expected and pending is None, 'The published library changed')
        from embedding_index_jobs import pending as index_pending
        check(not index_pending(self) and not self._queued_documents(), 'Document or index work is pending')
        directory, manifest, sources, _ = self._published_snapshot(expected)
        revision = 'R-'+ident
        document = next((item for item in manifest['documents'] if item['revision']==revision), None)
        check(document and document['collections']==[collection], 'Document is outside the current library')
        remaining, mapping = self._without_revision(manifest, sources, revision)
        policy = self._scope_policy(directory, manifest)
        check(policy is not None, 'Review the current library before deleting')
        policy = {**policy,'previous_snapshot':None}
        purge = {str(path.relative_to(self.root.parent)):self._purge_entry(path)
                 for path in self._published_purge_paths(ident, history, document['document'])}
        self._clean_publication_stages()
        with tempfile.TemporaryDirectory(prefix='.publishing-', dir=self.root) as stage:
            intent = Path(stage)/'removal'
            intent.mkdir(mode=0o700)
            replacement = None
            if mapping:
                destination = intent/'snapshot'
                destination.mkdir(mode=0o700)
                for item in remaining['documents']:
                    origin = mapping[item['revision']]
                    for name in (item['path'],origin['original']):
                        os.link(directory/name,destination/name,follow_symlinks=False)
                    self._verify_original(destination, origin)
                digest, source_digest, _ = intake.verify_snapshot(destination, remaining, mapping)
                intake.write_json(destination/'scope-policy.json',policy)
                replacement = self._publication_id(digest,source_digest,
                    intake.hash_bytes(intake.read_file(destination/'scope-policy.json',intake.MAX_METADATA)))
                for item in destination.iterdir():
                    with item.open('rb') as stream:
                        os.fsync(stream.fileno())
                intake.sync_directory(destination)
            if replacement in history:
                purge.pop('documents/snapshot-published-'+replacement)
            receipt = {'history':history,'replacement':replacement,'paths':purge,'collection':collection}
            save_status(intent,receipt,filename='publication.json')
            intake.sync_directory(intent)
            intent.rename(self.root/('.deleting-'+ident))
            intake.sync_directory(self.root)
        return receipt

    def remove_published(self, ident, request):
        """Prepare or resume an explicitly authorized permanent removal."""
        check(type(request) is dict and set(request)=={'collection','snapshot','confirm','finish'} and
              request['confirm'] is True and type(request['finish']) is bool and
              type(request['collection']) is str and COLLECTION.fullmatch(request['collection']) and
              (request['snapshot'] is None or type(request['snapshot']) is str and SNAPSHOT.fullmatch(request['snapshot'])),
              'Confirm deletion of the selected publication')
        ident = job_id(ident)
        with self._locked(removing=True):
            pending = self.published_deletion()
            check(pending is None or pending==ident, 'Finish the pending document removal first')
            stage = self.root/('.deleting-'+ident)
            if pending is None:
                check(not request['finish'] and request['snapshot'] is not None, 'Review the published document first')
                receipt = self._stage_document_removal(ident, request['collection'], request['snapshot'])
            else:
                receipt = intake.load_json(intake.private_dir(stage)/'publication.json')
            check(receipt['collection']==request['collection'], 'The library changed during removal')
            if not request['finish']:
                return {'pending':ident}
            self._clean_publication_stages()
            self._finish_published_removal(ident, stage, receipt)
            return {'deleted':True,'id':ident}

    def _finish_published_removal(self, ident, stage, receipt):
        history, replacement = receipt['history'], receipt['replacement']
        check(type(history) is list and history and all(
              type(item) is str and SNAPSHOT.fullmatch(item) for item in history) and
              (replacement is None or type(replacement) is str and SNAPSHOT.fullmatch(replacement)), 'Invalid published removal intent')
        paths = receipt['paths']
        roots = {'documents/jobs/'+ident, 'documents/R-'+ident, 'documents/.minilm-index.json'}
        check(type(paths) is dict and all(name in roots or (
              re.fullmatch(r'documents/snapshot-preview-[a-f0-9]{32}',name) or
              name.startswith('documents/snapshot-published-') and name[29:] in history or
              re.fullmatch(r'indexes/(?:[a-f0-9]{64}-[a-f0-9]{64}(?:-contextual-v[12])?\.bin|\.index-[a-z0-9_]{8})',name))
              for name in paths), 'Invalid published removal paths')
        active, pending = self._selector()
        selected = [replacement] if replacement else []
        check(pending is None and (active==history or active==selected), 'Publication changed during removal')
        reuse = replacement in history
        if reuse:
            # 0.9.22 receipts included the existing checkpoint in the purge.
            name = 'documents/snapshot-published-'+replacement
            if name in paths:
                check(self._purge_entry(self.root.parent/name)==paths[name], 'Removal target changed')
                paths = {path: inode for path, inode in paths.items() if path != name}
        if active==history:
            for name, inode in paths.items():
                check(self._purge_entry(self.root.parent/name)==inode, 'Removal target changed')
        if replacement:
            target = self.root/('snapshot-published-'+replacement)
            if active==history and not reuse and not target.exists():
                intake.private_dir(stage/'snapshot').rename(target)
                intake.sync_directory(self.root)
            if active==history or reuse:
                directory, manifest, sources, digest = self._published_snapshot(replacement)
                check('R-'+ident not in sources, 'Removal checkpoint contains the selected document')
                from catalogue import Catalogue
                Catalogue(directory,digest,allow_real=True)
                for source in sources.values():
                    self._verify_original(directory,source)
        if active==history:
            if replacement:
                save_status(self.root,selected,filename='published.json')
            else:
                (self.root/'published.json').unlink()
            intake.sync_directory(self.root)
        redundant = stage/'snapshot'
        if reuse and (redundant.exists() or redundant.is_symlink()):
            shutil.rmtree(intake.private_dir(redundant))
            intake.sync_directory(stage)
        for name, inode in paths.items():
            path = self.root.parent/name
            if not path.exists() and not path.is_symlink():
                continue
            check(self._purge_entry(path)==inode, 'Removal target changed')
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            intake.sync_directory(path.parent)
        check(set(item.name for item in stage.iterdir()) == {'publication.json'}, 'Unfinished publication cleanup')
        (stage/'publication.json').unlink()
        stage.rmdir()
        intake.sync_directory(self.root)

    def _publications(self):
        history, _ = self._publication_state()
        return history

    def _still_published(self, identity):
        with intake.workspace_state_lock(self.root):
            return self.published_deletion() is None and self._selector()[0][-1:] == [identity]

    def _published_snapshot(self, identity):
        check(type(identity) is str and SNAPSHOT.fullmatch(identity), 'Invalid publication identity')
        directory = intake.private_dir(self.root/('snapshot-published-' + identity))
        manifest = intake.read_file(directory/'catalogue.json', intake.MAX_METADATA)
        mapping = intake.read_file(directory/'source-map.json', intake.MAX_METADATA)
        digest = intake.hash_bytes(manifest)
        policy_path = directory/'scope-policy.json'
        policy_hash = None
        policy_bytes = None
        if policy_path.exists() or policy_path.is_symlink():
            policy_bytes = intake.read_file(policy_path,intake.MAX_METADATA)
            policy_hash = intake.hash_bytes(policy_bytes)
        decoded = intake.decode_json(manifest)
        check(self._publication_id(digest, intake.hash_bytes(mapping), policy_hash) == identity,
              'Published snapshot changed')
        self._scope_policy(directory, decoded, raw=policy_bytes)
        return directory, decoded, intake.decode_json(mapping), digest

    @staticmethod
    def _scope_policy(directory, manifest, *, raw=None):
        path = directory/'scope-policy.json'
        if not path.exists() and not path.is_symlink():
            return None
        if raw is None:
            raw = intake.read_file(path,intake.MAX_METADATA)
            # Bind this exact policy read, including direct readbacks after the
            # initial snapshot verification. A sidecar swap cannot change scope.
            if directory.name.startswith('snapshot-published-'):
                identity = Queue._publication_id(
                    intake.hash_bytes(intake.read_file(directory/'catalogue.json',intake.MAX_METADATA)),
                    intake.hash_bytes(intake.read_file(directory/'source-map.json',intake.MAX_METADATA)),
                    intake.hash_bytes(raw))
                check(directory.name == 'snapshot-published-' + identity, 'Published scope policy changed')
        policy = intake.decode_json(raw)
        fields = {'schema_version','context_revision','dimensions','collections'}
        check(type(policy) is dict and set(policy) in (fields, fields | {'previous_snapshot'})
              and type(policy['schema_version']) is int and policy['schema_version'] == 1,
              'Invalid published scope policy')
        if 'previous_snapshot' in policy:
            previous = policy['previous_snapshot']
            check(previous is None or (type(previous) is str and SNAPSHOT.fullmatch(previous)),
                  'Invalid publication predecessor')
        entries = policy['collections']
        check(type(entries) is list and 1 <= len(entries) <= 50, 'Invalid reviewed collection list')
        collections = {entry['id']:entry['applicability'] for entry in manifest['collections']}
        seen = set()
        for entry in entries:
            check(type(entry) is dict and set(entry) == {'id','applicability'}
                  and type(entry['id']) is str and entry['id'] in collections and entry['id'] not in seen,
                  'Invalid reviewed collection')
            seen.add(entry['id'])
            checked = checked_scope({k:policy[k] for k in ('context_revision','dimensions')} |
                                    {'applicability':entry['applicability']}, retained=True)
            check(checked['dimensions'] == policy['dimensions']
                  and checked['applicability'] == entry['applicability'] == collections[entry['id']],
                  'Published collection scope changed')
        check(all(key in manifest['dimensions'] and set(options) <= set(manifest['dimensions'][key])
                  for key, options in policy['dimensions'].items()), 'Published scope dimensions changed')
        return policy

    def published_scopes(self, *, archive=False, allow_deletion=False):
        if archive:
            # Migration review reads a sealed, private archive. Never add a lock file to it.
            history, pending = self._read_publication_state(allow_deletion=allow_deletion)
            check(pending is None, 'Archive contains a pending publication')
        else:
            history = self._publications()
        if not history:
            return {'collections': [], 'library_collections': self.library_collections({})} if archive else {'collections': []}
        directory, manifest, _, _ = self._published_snapshot(history[-1])
        policy = self._scope_policy(directory, manifest)
        collections = []
        for entry in (policy or {}).get('collections', []):
            job = next((doc['revision'][2:] for doc in manifest['documents']
                        if entry['id'] in doc['collections'] and doc['state'] == 'published'
                        and doc['revision'].startswith('R-') and JOB.fullmatch(doc['revision'][2:])), None)
            collections.append(dict(entry, job=job))
        restricted = any(row['applicability'] for row in manifest['collections'] + manifest['documents'])
        return {'collections': collections, 'retired_applicability': restricted,
                **({'library_collections': self.library_collections(manifest)} if archive else {})}

    def _published_revisions(self):
        history = self._publications()
        return self._published_snapshot(history[-1])[2].keys() if history else ()

    @staticmethod
    def _publication_id(manifest_hash, map_hash, policy_hash=None):
        bound = manifest_hash + map_hash
        if policy_hash is not None:
            bound = 'tcrc-scoped-publication-v1:' + bound + policy_hash
        return intake.hash_bytes(bound.encode('ascii'))

    def publish(self, ident, change):
        fields = {'version','collection','confirm','replacements','scope','active_snapshot'}
        check(type(change) is dict and set(change) in (fields, fields | {'edition'}, fields | {'correction'})
              and change['confirm'] is True and type(change['replacements']) is list,
              'Explicit publication confirmation required')
        scoped = checked_scope(change['scope'])
        expected = change['active_snapshot']
        check(expected is None or (type(expected) is str and re.fullmatch(r'[a-f0-9]{64}',expected)),
              'Invalid active publication binding')
        with self._locked():
            working, source, original_bytes, _, _, review, version = self._draft(ident)
            collection = review['collections'][0]
            if change['version'] != version or change['collection'] != collection:
                raise StaleReview('Review changed')
            revision = review['revision']
            history, pending = self._publication_state()
            self._clean_publication_stages()
            active = history[-1] if history else None
            retry = expected != active
            prior = history[-2] if len(history) > 1 else None
            if retry and (not history or expected != prior or pending):
                raise StaleReview('Published collection scope changed; refresh before publishing')
            base = None
            if expected:
                previous, manifest, sources, _ = self._published_snapshot(expected)
                policy = self._scope_policy(previous, manifest)
                base = (expected, dict(manifest), dict(sources), policy)
            else:
                manifest = {'schema_version':1,'synthetic_only':False,'dimensions':{},
                            'collections':[],'documents':[],'replacements':[]}
                sources = {}
                policy = None
            retained = next((d for d in manifest['documents'] if d['revision'] == revision), None)
            correction = change.get('correction') is True
            if correction or not retained:
                confirmed = dict(review,state='published',reviewed_blank_pages=intake.flagged_pages(source))
                doc, text, source = intake.reviewed_document(self.root, working.name, review=confirmed)
                original = revision+'-'+source['original']
                mapping = {revision:dict(source, original=original)}
                check(intake.hash_bytes(original_bytes)==source['original_sha256'],'Original changed')
            if correction:
                check(retained and review.get('correction_base')==expected and policy and not change['replacements'],
                      'Start corrections from the current published document')
                # Copy edition dates and inherited cutoffs from the verified base.
                cutoffs = {part['locator']:part['replaced_before'] for part in retained['passages']
                           if 'replaced_before' in part}
                doc = {**retained,'sha256':doc['sha256'],'passages':[
                    dict(part,replaced_before=cutoffs[part['locator']]) if part['locator'] in cutoffs else part
                    for part in doc['passages']]}
                self._check_correction(manifest, retained, doc, sources, mapping)
                if doc==retained and sources[revision]==mapping[revision]:
                    check(not retry and pending is None, 'Published library changed')
                    return {'published':True,'snapshot':active,'changed':False}
                manifest['documents'] = [doc if item['revision']==revision else item for item in manifest['documents']]
                sources.update(mapping)
            elif not retained:
                manifest['documents'] = manifest['documents'] + [doc]
                sources.update(mapping)
            else:
                check(collection in retained['collections'], 'Published revision is outside this library')
            if collection not in {c['id'] for c in manifest['collections']}:
                manifest['collections'] = manifest['collections'] + [{'id':collection,'applicability':{}}]
            predecessor = self.status(ident).get('edition_of')
            edition = change.get('edition')
            if not retained and predecessor:
                from catalogue import day
                check(type(edition) is dict and set(edition) == {'predecessor','effective_from','confirm_same_date'}
                      and edition['predecessor'] == predecessor and type(edition['confirm_same_date']) is bool
                      and not change['replacements'] and base is not None, 'Confirm the whole-document replacement')
                prior_doc = self._edition_tip(base[1], predecessor, collection)
                check(prior_doc['document'] == doc['document'], 'Replacement document identity changed')
                when = day(edition['effective_from'])
                check(when is not None, 'Choose the replacement date')
                established = manifest.get('document_replacements', [])
                prior_edge = next((edge for edge in established if edge['successor'] == predecessor), None)
                check(edition['confirm_same_date'] or all(edition['effective_from'] != date for date in
                      (prior_doc['effective_from'], (prior_edge or {}).get('effective_from'))),
                      'Confirm a correction on the same effective date')
                manifest['schema_version'] = max(manifest['schema_version'], 2)
                manifest['document_replacements'] = established + [
                    {'predecessor':predecessor,'successor':revision,'effective_from':when.isoformat()}]
            else:
                check(edition is None, 'Unexpected whole-document replacement')
            check(not any(entry['applicability'] for entry in manifest['collections'] + manifest['documents']),
                  'Review predecessor applicability in the previous matched release')
            if not correction:
                reviewed = {entry['id']:entry for entry in (policy or {}).get('collections', [])}
                reviewed[collection] = {'id':collection,'applicability':{}}
                policy = {'schema_version':1, **scoped, 'collections':[reviewed[key] for key in sorted(reviewed)]}
                del policy['applicability']
            edges = list(manifest['replacements'])
            for edge in change['replacements']:
                check(type(edge) is dict and type(edge.get('successor')) is str and
                      edge['successor'].startswith(revision + ':'), 'Select a passage in this revision')
                if edge not in edges:
                    edges.append(edge)
            manifest['replacements'] = edges
            if retained and base and manifest == base[1] and policy == {
                    key:value for key,value in (base[3] or {}).items() if key != 'previous_snapshot'} and not retry and pending is None:
                return {'published':True,'snapshot':active}
            # A legacy exact replay keeps its prior ID and never rewrites the snapshot.
            current_policy = self._scope_policy(*self._published_snapshot(active)[:2]) if retry else None
            if not retry or 'previous_snapshot' in (current_policy or {}):
                policy['previous_snapshot'] = expected
            self._check_publication_step(base, manifest, sources, policy)
            # Assemble one verified publication. Retained sources share immutable files.
            with tempfile.TemporaryDirectory(prefix='.publishing-', dir=self.root) as stage:
                directory = Path(stage)/'snapshot'
                directory.mkdir(mode=0o700)
                for item in manifest['documents']:
                    rev = item['revision']
                    original = sources[rev]['original']
                    check(original in [rev+'-original'+ext for ext in ('.txt','.md','.pdf')] and
                          item['path'] == rev+'.md', 'Invalid snapshot source')
                    if rev==revision and (correction or not retained):
                        intake.write_file(directory/item['path'],text)
                        if correction:
                            os.link(previous/original,directory/original,follow_symlinks=False)
                        else:
                            intake.write_file(directory/original,original_bytes)
                    else:
                        for name in (item['path'],original):
                            os.link(previous/name,directory/name,follow_symlinks=False)
                    self._verify_original(directory, sources[rev])
                digest, map_hash, catalogue = intake.verify_snapshot(directory, manifest, sources)
                intake.write_json(directory/'scope-policy.json',policy)
                self._scope_policy(directory, manifest)
                policy_hash = intake.hash_bytes(intake.read_file(directory/'scope-policy.json',intake.MAX_METADATA))
                identity = self._publication_id(digest, map_hash, policy_hash)
                # Exact retries are harmless even when the first response was
                # lost. A stale form cannot overwrite a different publication.
                if retry and identity != active:
                    raise StaleReview('Published collection scope changed; refresh before publishing')
                if pending is not None and identity != pending:
                    raise StaleReview('Retry the interrupted publication with its original review')
                check(identity not in history[:-1], 'A historical publication cannot become current again')
                if identity != active and pending is None:
                    # Old publications and exact retries keep their existing identity.
                    # A new publication must fit even after an unrelated deletion.
                    from embedding_index import check_full_build
                    from openai_adapter import AdapterError
                    try:
                        check_full_build(catalogue, Path(__file__).resolve().parents[1] / 'cl100k_base.tiktoken')
                    except AdapterError as error:
                        if error.reason not in ('embedding_corpus_limit', 'embedding_index_token_limit',
                                                'embedding_input_limit', 'embedding_body_limit'):
                            raise
                        raise CorrectionRefused(error.reason) from None
                    save_status(self.root, {'history':history,'pending':identity}, filename='published.json')
                    intake.sync_directory(self.root)
                target = self.root/('snapshot-published-' + identity)
                if target.exists():
                    self._published_snapshot(identity)
                    from catalogue import Catalogue
                    Catalogue(target, digest, allow_real=True)
                    for source in sources.values():
                        self._verify_original(target, source)
                else:
                    for path in directory.iterdir():
                        with path.open('rb') as stream:
                            os.fsync(stream.fileno())
                    intake.sync_directory(directory)
                    directory.rename(target)
                    intake.sync_directory(self.root)
                if not history or history[-1] != identity:
                    save_status(self.root, history + [identity], filename='published.json')
                    intake.sync_directory(self.root)
            return {'published':True, 'snapshot':identity, **({'changed':True} if correction else {})}

    def _clean_publication_stages(self):
        for path in self.root.glob('.publishing-*'):
            if re.fullmatch(r'\.publishing-[a-z0-9_]{8}', path.name):
                self._check_stage(path)
                shutil.rmtree(path)
                intake.sync_directory(self.root)
        for path in self.root.glob('.publication-selector-*'):
            if re.fullmatch(r'\.publication-selector-[a-z0-9_]{8}', path.name):
                info = path.lstat()
                check(S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                      and not info.st_mode & 0o077, 'Invalid publication selector stage')
                path.unlink()

    @staticmethod
    def _check_stage(path):
        # Scratch can be incomplete. Trust only the private application layout
        # and reject foreign storage before recursively removing anything.
        device = intake.private_dir(path).stat().st_dev
        revision_file = re.compile(r'source\.md|source\.json|review\.json|original\.(?:pdf|txt|md)|contract_chunks\.jsonl|chunker-report\.json')
        snapshot_file = re.compile(r'catalogue\.json|source-map\.json|scope-policy\.json|private-preview\.json|R-[a-f0-9]{32}(?:-original)?\.(?:md|txt|pdf)')
        prefix = (path.name,) if intake.PREVIEW_SNAPSHOT.fullmatch(path.name) else ()
        for entry in path.rglob('*'):
            parts = prefix + entry.relative_to(path).parts
            info = entry.lstat()
            check(info.st_dev==device and info.st_uid==os.getuid() and not info.st_mode & 0o077,
                  'Unverified publication stage member')
            if stat.S_ISDIR(info.st_mode):
                valid = (len(parts)==1 and (parts[0] in ('snapshot','removal') or
                         re.fullmatch(r'R-[a-f0-9]{32}',parts[0]) or intake.PREVIEW_SNAPSHOT.fullmatch(parts[0]))
                         or parts==('removal','snapshot'))
            elif stat.S_ISREG(info.st_mode):
                valid = (parts==(intake.PREVIEW_MARKER,) or
                         len(parts)==2 and (
                             re.fullmatch(r'R-[a-f0-9]{32}',parts[0]) and revision_file.fullmatch(parts[1]) or
                             (parts[0]=='snapshot' or intake.PREVIEW_SNAPSHOT.fullmatch(parts[0])) and snapshot_file.fullmatch(parts[1]) or
                             parts[0]=='removal' and re.fullmatch(r'publication\.json|\.status-[a-z0-9_]{8}',parts[1])) or
                         len(parts)==3 and parts[:2]==('removal','snapshot') and snapshot_file.fullmatch(parts[2]))
            else:
                valid = False
            check(valid, 'Unverified publication stage member')

    @staticmethod
    def _verify_original(directory, source):
        raw = intake.read_file(directory/source['original'], MAX_RETAINED_ORIGINAL)
        check(intake.hash_bytes(raw) == source['original_sha256'], 'Published original changed')
        return raw

    def published_evidence(self, request, *, reopen=False, _catalogue_factory=None, _request_fits=None,
                           _semantic_payload=None, _bind_evidence=None):
        from catalogue import Catalogue, Scope, day
        fields = {'collections','selected','as_of','selections','context_revision','dimensions'}
        fields |= {'snapshot'} if reopen else {'question'}
        if reopen:
            fields.add('source_refs' if 'source_refs' in request else 'citation_id')
        optional = set() if reopen else {'evidence_budget', 'terminology', 'document'}
        check(type(request) is dict and fields <= set(request) <= fields | optional)
        descriptive = {}
        terms = request.get('terminology', {})
        check(type(terms) is dict and all(type(v) is str and 0 < len(v.encode()) <= 100 and v.isprintable()
              for pair in terms.items() for v in pair))
        if terms:
            descriptive['terminology'] = terms
        budget = request.get('evidence_budget', 12)
        check(type(budget) is int and budget in (12, 16, 24, 32))
        reply_limit = MAX_INDEXED_REPLY if 'evidence_budget' in request else MAX_REPLY
        # The trusted WordPress caller supplies the live schema, never the browser.
        checked_scope({k:request[k] for k in ('context_revision','dimensions')} |
                                       {'applicability':request['dimensions']})
        ids = request['collections']
        check(type(ids) is list and 0 < len(ids) <= 50 and all(type(k) is str and COLLECTION.fullmatch(k)
              and not k.startswith('synthetic-') for k in ids) and len(ids) == len(set(ids)))
        selected = request['selected']
        check(selected in ids or (selected is None and not reopen))
        at = day(request['as_of'])
        check(at is not None)
        rows = request['selections']
        check(rows == [], 'Retired organization applicability selections are unsupported')
        history = self._publications()  # atomic selector; published files are retained
        if not history:
            return {'missing':True}
        active = history[-1]
        identity = request['snapshot'] if reopen else active
        if identity not in history:
            return {'missing':True}
        active_directory, active_manifest, active_mapping, active_digest = self._published_snapshot(active)
        published_ids = {entry['id'] for entry in active_manifest['collections']}
        if not set(ids).intersection(published_ids) or (selected is not None and selected not in published_ids):
            # A configured but unpopulated agreement family is missing source
            # material, not a reason to fall back to another family's agreement.
            return {'missing':True}
        policy = self._scope_policy(active_directory, active_manifest)

        def refusal(reason, status='clarification_required'):
            if reopen:
                return {'missing':True}
            return {'status':status,'reason':reason,'collection':None,'evidence':[],
                    'as_of':at.isoformat(),'snapshot':identity,'circumstances':rows,**descriptive}

        if policy is None:
            return refusal('scope_review_required')
        if any(entry['applicability'] for entry in active_manifest['collections'] + active_manifest['documents']):
            return refusal('retired_applicability')
        allowed_ids = set(ids).intersection(entry['id'] for entry in policy['collections'])
        if not allowed_ids or (selected is not None and selected not in allowed_ids):
            return refusal('scope_review_required')
        directory, _, mapping, digest = self._published_snapshot(identity)
        if _catalogue_factory is None:
            cat = Catalogue(directory, digest, allow_real=True, evidence_budget=budget)
        else:
            cat = _catalogue_factory(directory, digest, allow_real=True)
        scope = Scope(frozenset(allowed_ids.intersection(cat.collections)), frozenset({'member'}), request.get('document'))
        # Historical citations retain their exact snapshot. The CURRENT reviewed
        # collection gate is checked above, then the historical source's own gate.
        historical_context = {}
        extractions = {}
        eligible = {}
        heading_sources = {}

        def source_locations(items, collection, *, governing=True):
            located = []
            for item in items:
                revision = item['revision_id']
                source = mapping[revision]
                if revision not in extractions:
                    raw = (intake.read_file(directory/(revision+'.md'), intake.MAX_TEXT)
                           if source['original'].endswith('.pdf') else None)
                    if raw is not None:
                        check(intake.hash_bytes(raw)==source['text_sha256'], 'Extraction changed')
                    extractions[revision] = intake.span_extraction(raw,source,source['pages']) if raw else None
                extraction = extractions[revision]
                passage = cat.passages[item['citation_id']]
                pages = []
                if extraction:
                    pages = (extraction.physical_pages(*passage.chars) if passage.chars else
                             intake.pages_for_span(extraction.lines,source['pages'],passage.first_line,passage.last_line))
                result = dict(item, printed_label=passage.label or passage.locator,
                              original_sha256=source['original_sha256'], physical_pages=pages)
                if collection not in eligible:
                    eligible[collection] = cat._allowed(scope, collection, historical_context, at)
                allowed = eligible[collection]
                if governing and passage.chars:
                    parts = cat._group_index.get((revision, passage.group), (passage,))
                    parent = cat._structural_parent([part for part in parts if part.citation_id in allowed], allowed)
                    path = cat.structure.governing_path(passage.citation_id, allowed, parent)
                    for heading in path:
                        carrier = allowed[heading.carrier]
                        check(cat._reopen_passage(carrier, heading_sources) == carrier.public(),
                              'Published heading changed')
                else:
                    path = cat.structure.path(passage.citation_id, allowed)
                if path:
                    result['heading_path'] = [heading.public(
                        extraction.physical_pages(heading.start, heading.end) if extraction else [])
                        for heading in path]
                located.append(result)
            return located

        def located_payload(candidate, *, governing=True):
            return dict(candidate, snapshot=identity, circumstances=rows,
                        evidence=source_locations(candidate['evidence'], candidate['collection'],
                                                  governing=governing), **descriptive)

        if _semantic_payload is not None:
            def semantic_payload(candidate):
                for revision in sorted({item['revision_id'] for item in candidate['evidence']}):
                    self._verify_original(directory, mapping[revision])
                # Selector representations already choose their own verified paths.
                return located_payload(candidate, governing=False)

            _semantic_payload(semantic_payload)

        def response_fits(candidate):
            payload = located_payload(candidate)
            return (all(len(item.get('heading_path', ())) <= 12 for item in payload['evidence'])
                    and len(json.dumps({'code':200,'data':payload},ensure_ascii=True,separators=(',',':'))) < reply_limit
                    and (_request_fits is None or _request_fits(payload)))

        if reopen:
            if cat.resolve(scope, historical_context, at, selected) != ('selected', selected):
                return {'missing':True}
            allowed = cat._allowed(scope, selected, historical_context, at)
            if active != identity:
                # Historical dates and replacements belong to the cited snapshot.
                # Withdrawal and document permissions belong to the current one.
                visible_revisions = {doc['revision'] for doc in active_manifest['documents']
                    if doc['state'] == 'published' and selected in doc['collections']
                    and scope.audiences.intersection(doc['audiences'])
                    and not doc['applicability']}
                allowed = {key: row for key, row in allowed.items() if row.revision in visible_revisions}
            eligible[selected] = allowed
            batch = 'source_refs' in request
            refs = request['source_refs'] if batch else {request['citation_id']: None}
            check(type(refs) is dict and 0 < len(refs) <= 64 and all(
                type(key) is str and 0 < len(key) <= 193 and
                (digest is None or type(digest) is str and re.fullmatch(r'[a-f0-9]{64}', digest))
                for key, digest in refs.items()), 'Invalid source verification batch')
            verified = {}
            items = []
            for key, expected in refs.items():
                if not cat.citation_available(key, allowed, at):
                    return {'missing':True}
                item = cat._reopen_passage(allowed[key], extractions if batch else None)
                if item is None or expected is not None and item['excerpt_sha256'] != expected:
                    return {'missing':True}
                verified[key] = item['excerpt_sha256']
                items.append(item)
            if batch:
                for revision in {allowed[key].revision for key in refs}:
                    self._verify_original(directory, mapping[revision])
                check(self._still_published(active), 'Active publication changed')
                return {'snapshot':identity, 'active_snapshot':active, 'collection':selected, 'as_of':at.isoformat(),
                        'verified':verified}
        else:
            result = cat.retrieve(scope, historical_context, at, request['question'], selected=selected, limit=3,
                                  evidence_fits=response_fits)
            items = result['evidence']
            if items:
                check(cat.validate_evidence(scope, historical_context, at, result['collection'], items),
                      'Published evidence changed')
        for revision in sorted({item['revision_id'] for item in items}):
            self._verify_original(directory,mapping[revision])
        items = source_locations(items, selected if reopen else result['collection'])
        # Reopening also uses current policy; a concurrent scope change must not
        # disclose a formerly eligible historical source after verification.
        check(self._still_published(active), 'Active publication changed')
        if reopen:
            return {'collection':selected,'as_of':at.isoformat(),'snapshot':identity,'evidence':items[0]}
        result.update(snapshot=identity,circumstances=rows,evidence=items,**descriptive)
        # Budget for the portable transport's wrapper and terminating newline.
        if len(json.dumps({'code':200,'data':result},ensure_ascii=True,separators=(',',':'))) >= reply_limit:
            result.update(status='scope_too_broad', reason='evidence_limit',
                          collection=None, evidence=[])
        # Verification can overlap a commit. Ordinary research must return only
        # evidence that is still active after all corpus and original reads.
        check(self._still_published(identity), 'Active publication changed')
        if _bind_evidence is not None and result['status'] == 'candidate_evidence':
            collection = result['collection']
            canonical = tuple(cat.passages[row['citation_id']].public() for row in items)

            def verify():
                check(self._still_published(identity), 'Active publication changed')
                current_directory, current_manifest, current_sources, current_digest = self._published_snapshot(identity)
                check(current_digest == digest and current_sources == mapping
                      and self._scope_policy(current_directory, current_manifest) == policy,
                      'Published evidence changed')
                check(cat.validate_evidence(scope, historical_context, at, collection, list(canonical)),
                      'Published evidence changed')
                for revision in sorted({item['revision_id'] for item in canonical}):
                    self._verify_original(current_directory, current_sources[revision])
                check(self._still_published(identity), 'Active publication changed')

            _bind_evidence(verify)
        return result

    def _replace_draft(self, ident, revision_dir, source, data, review, history):
        import ctypes
        self._clean_publication_stages()
        previews = self._draft_snapshots(ident, review['document'], review['revision'],
                                         ['snapshot-published-'+key for key in history])
        with tempfile.TemporaryDirectory(prefix='.publishing-', dir=self.root) as temporary:
            directory = Path(temporary)/revision_dir.name
            directory.mkdir(mode=0o700)
            for name in (source['original'],'contract_chunks.jsonl','chunker-report.json'):
                if (revision_dir/name).exists():
                    os.link(revision_dir/name,directory/name,follow_symlinks=False)
            intake.write_file(directory/'source.md',data)
            intake.write_json(directory/'source.json',source)
            intake.write_json(directory/'review.json',review)
            intake.reviewed_document(directory.parent,directory.name,draft_view=True)
            for member in directory.iterdir():
                with member.open('rb') as stream:
                    os.fsync(stream.fileno())
            intake.sync_directory(directory)
            # Both directories are private and on the same Linux filesystem.
            # Rename exchange ensures readers see a complete old or new draft.
            exchange = getattr(ctypes.CDLL(None,use_errno=True),'renameat2',None)
            if exchange is None:
                raise CorrectionRefused('storage')
            for preview in previews:
                self._check_stage(preview)
            pointer = self._preview_record(ident)
            if pointer is not None:
                preview = next((p for p in previews if p.name==pointer['snapshot']), None)
                check(preview is not None, 'Cannot verify legacy preview pointer')
                old_source = intake.load_json(revision_dir/'source.json')
                self._load_preview(ident,pointer,review['collections'][0],old_source)
                marker = Path(temporary)/intake.PREVIEW_MARKER
                intake.write_json(marker, {'snapshot':preview.name,'revision':review['revision'],
                                           'catalogue_sha256':pointer['catalogue_sha256']})
                with marker.open('rb') as stream:
                    os.fsync(stream.fileno())
                marker.replace(preview/intake.PREVIEW_MARKER)
                intake.sync_directory(preview)
                (self.path(ident)/'preview.json').unlink()
                intake.sync_directory(self.path(ident))
            # Detach verified previews before touching any member of their catalogues.
            for preview in previews:
                preview.rename(Path(temporary)/preview.name)
            if previews:
                intake.sync_directory(Path(temporary))
                intake.sync_directory(self.root)
            if exchange(-100,os.fsencode(directory),-100,os.fsencode(revision_dir),2):
                raise CorrectionRefused('storage')
            intake.sync_directory(self.root)
            intake.sync_directory(directory.parent)

    @staticmethod
    def _published_review(document, source):
        revision = document['revision']
        review = {key:value for key,value in document.items()
                  if key not in {'path','sha256','passages','edition_from','edition_before'}}
        review.update(state='draft',reviewed_blank_pages=intake.flagged_pages(source),passages=[])
        for item in document['passages']:
            part = {key:value for key,value in item.items() if key not in {'sha256','replaced_before'}}
            check(all(ref.startswith(revision+':') for ref in part['references']), 'Review requires local context references')
            part['references'] = [ref.removeprefix(revision+':') for ref in part['references']]
            review['passages'].append(part)
        return review

    @classmethod
    def _correction_changed(cls, review, source, document, published_source):
        return (source['text_sha256']!=published_source['text_sha256'] or
                review['passages']!=cls._published_review(document,published_source)['passages'])

    def correction(self, ident, change):
        check(type(change) is dict and set(change)-{'restart'}=={'snapshot','cancel','version'} and
              type(change.get('restart',False)) is bool and
              type(change['cancel']) is bool and type(change['snapshot']) is str and SNAPSHOT.fullmatch(change['snapshot']),
              'Invalid correction request')
        with self._locked():
            history,pending = self._publication_state()
            check(history and not pending, 'Complete the interrupted publication first')
            if history[-1]!=change['snapshot']:
                raise StaleReview('The library changed')
            try:
                directory,working_source,_,_,_,review,version = self._draft(ident)
            except (OSError, ValueError):
                raise CorrectionRefused('retained_review') from None
            snapshot,manifest,sources,_ = self._published_snapshot(history[-1])
            revision = 'R-'+ident
            retained = next((item for item in manifest['documents'] if item['revision']==revision),None)
            check(retained is not None,'Select a published document')
            if change['cancel']:
                if review.get('correction_base') is None or version!=change['version']:
                    raise StaleReview('The correction changed')
            elif review.get('correction_base')==history[-1]:
                self._clean_publication_stages()
                return {'editing':True}
            if (not change['cancel'] and review.get('correction_base') is not None and
                    self._correction_changed(review,working_source,retained,sources[revision])):
                if change.get('restart') is not True or version!=change['version']:
                    raise StaleReview('Restarting corrections discards unapplied changes')
            source = dict(sources[revision],original='original'+Path(sources[revision]['original']).suffix)
            data = intake.read_file(snapshot/retained['path'],intake.MAX_TEXT)
            review = self._published_review(retained,source)
            if not change['cancel']:
                review['correction_base'] = history[-1]
            self._replace_draft(ident,directory,source,data,review,history)
        return {'editing':not change['cancel']}

    def edit(self, ident, change):
        check(type(change) is dict and type(change.get('version')) is str and SNAPSHOT.fullmatch(change['version']),
              'Invalid review version')
        op=change.get('op')
        fields={'metadata':{'title','collection','authority','effective_from','effective_to'},'rename':{'index','locator'},
                'split':{'index','after','locator'},'merge':{'index'},'split_oversized':set(),
                'wording':{'index','texts'},'remove':{'index'},'add':{'index','page','text','locator'}}
        check(type(op) is str and op in fields and
              set(change)-{'correction_base'}==fields[op]|{'op','version'},'Invalid review edit')
        with self._locked():
            history,pending = self._publication_state()
            check(pending is None, 'Complete the interrupted publication before editing')
            rev,source,_,lines,pages,review,version = self._draft(ident)
            if change['version']!=version:
                raise StaleReview('Review changed; refresh before editing')
            published = self._published_snapshot(history[-1]) if history else None
            retained = published and next((item for item in published[1]['documents']
                                          if item['revision']==review['revision']),None)
            if retained:
                check(op!='metadata' and review.get('correction_base')==change.get('correction_base')==history[-1],
                      'Start corrections from the current published document')
            elif 'correction_base' in change:
                raise StaleReview('The published correction changed')
            passages=review['passages']
            pdf=source['original']=='original.pdf'
            data=''.join(lines).encode('utf-8')
            extraction = intake.span_extraction(data,source,pages)
            content_edit=op in ('wording','remove','add')
            converted = not source.get('span_format') and (content_edit or op in ('rename','split'))
            if converted:
                for position,part in enumerate(passages):
                    start,end=part['lines']
                    part.update(label=passage_display_label(part['locator']),group='review-group-'+str(position),
                                chars=[extraction.offsets[start-1],extraction.offsets[end]])
                source['span_format']=1
                source['flagged_pages']=intake.flagged_pages(source)
            if content_edit:
                if op=='wording' and type(change['index']) is int and 0<=change['index']<len(passages):
                    if intake.oversized_passage(passages[change['index']],lines):
                        raise CorrectionRefused('split_required')
                if op=='wording' and type(change['index']) is int and 0<=change['index']<len(passages):
                    pieces = [extraction.text[left:right] for _,left,right in
                              intake.edit_segments(extraction,source,*passages[change['index']]['chars'])]
                    if (type(change['texts']) is list and all(isinstance(piece,str) for piece in change['texts']) and
                            [piece.replace('\r\n','\n').replace('\r','\n') for piece in change['texts']]==pieces):
                        return {'state':'draft','saved':True}
                data,source,review['passages'] = intake.revise_text(source,passages,extraction,change)
                lines,pages = intake.source_lines(data),source['pages']
                extraction = intake.span_extraction(data,source,pages)
            elif op=='metadata':
                for key in ('title','authority','effective_from','effective_to'):
                    review[key]=change[key]
                review['collections']=[change['collection']]
            elif op=='split_oversized':
                review['passages']=split_context_ranges(passages,lines,pages,source)
            else:
                index=change['index']
                check(type(index) is int and 0<=index<len(passages),'Invalid passage')
                p=passages[index]
                a,b=p['lines']
                if source.get('span_format'):
                    edit_span(passages,index,change,extraction)
                else:
                    check(index+1<len(passages),'No next passage')
                    p['lines']=[a,passages[index+1]['lines'][1]]
                    passages.pop(index+1)
            flags=intake.flagged_pages(source)
            self._check_review(ident,review,lines,pages,pdf,extraction=extraction if source.get('span_format') else None,
                               document=review['document'],flags=flags)
            if retained:
                _,manifest,sources,_=published
                cutoffs={p['locator']:p['replaced_before'] for p in retained['passages'] if 'replaced_before' in p}
                proposed=[]
                for part in review['passages']:
                    start,end=part.get('chars') or [extraction.offsets[part['lines'][0]-1],extraction.offsets[part['lines'][1]]]
                    digest=intake.hash_bytes(extraction.text[start:end].encode('utf-8'))
                    row=dict(part,sha256=digest)
                    if part['locator'] in cutoffs:
                        row['replaced_before']=cutoffs[part['locator']]
                    proposed.append(row)
                self._check_correction(manifest,retained,dict(retained,passages=proposed),sources,
                                       {review['revision']:dict(source,original=sources[review['revision']]['original'])})
            if content_edit or converted:
                self._replace_draft(ident,rev,source,data,review,history)
            else:
                save_status(rev,review,filename='review.json')
            return {'state':'draft','saved':True}

    def _queued_documents(self):
        return any(intake.load_json(path/'status.json')['state'] in ('queued','processing')
                   for path in self.jobs.iterdir() if JOB.fullmatch(path.name))

    def work_pending(self):
        with self.lock, intake.workspace_state_lock(self.root):
            return self._queued_documents()

    def run_one(self):
        check(self.owner is not None,'Extraction requires the worker lock')
        # Restart during processing is explicit failure, not silent rerun. Original is retained.
        with self._locked():
            paths=sorted(p for p in self.jobs.iterdir() if JOB.fullmatch(p.name))
            selected=None
            for p in paths:
                state=intake.load_json(p/'status.json')['state']
                if state=='processing':
                    save_status(p,{'state':'failed','summary':None,'message':'Processing interrupted. Original retained; review private files before submitting again.'})
                elif state=='queued' and selected is None:
                    selected=p
            if selected is None:return False
            save_status(selected,{'state':'processing','summary':None,'message':None})
        try:
            # The child can commit a revision even if this parent is killed.
            # Keep the same lock open through the child's final filesystem write.
            with subprocess.Popen([sys.executable,'-B',str(Path(__file__).resolve()),'--process',str(self.root),selected.name,str(self.chunker)],
                    stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True,pass_fds=(self.owner,)) as child:
                try: output,_=child.communicate(timeout=PROCESS_TIMEOUT)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid,signal.SIGKILL);child.communicate();raise
                check(child.returncode==0 and len(output)<=65536,'Extraction failed')
            summary=json.loads(output)
            if summary=={'state':'empty_extraction'}:
                save_status(selected,{'state':'failed','summary':None,
                                      'message':'No substantive text was extracted. Original retained. Check for scanned or folio-only pages.'})
                return True
            check(summary.get('state')=='draft' and summary.get('revision')=='R-'+selected.name,'Draft not confirmed')
            with self._locked():
                save_status(selected,{'state':'draft','summary':summary,'message':None})
                # Keep deletion from racing the worker's final upload cleanup.
                try:(selected/('upload'+self.status(selected.name)['kind'])).unlink()
                except OSError:pass
        except (OSError,ValueError,subprocess.SubprocessError,AttributeError,TypeError):
            save_status(selected,{'state':'failed','summary':None,'message':'Extraction did not complete. Original retained. Check the PDF text layer, 5 MiB extracted-text limit and processing choice.'})
        return True

if __name__=='__main__':
    try:
        check(len(sys.argv)==5 and sys.argv[1]=='--process')
        root=intake.private_dir(Path(sys.argv[2]));job=intake.private_dir(root/'jobs'/job_id(sys.argv[3]))
        # Bound child CPU and file size; the existing container memory limit covers both processes.
        import resource
        resource.setrlimit(resource.RLIMIT_CPU,(100,105))
        resource.setrlimit(resource.RLIMIT_FSIZE,(intake.MAX_INDEX,intake.MAX_INDEX))
        print(json.dumps(process(root,job,Path(sys.argv[4]))))
    except intake.EmptyExtraction:
        print(json.dumps({'state':'empty_extraction'}))
    except Exception:
        raise SystemExit(1) from None
