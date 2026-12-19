"""Local document intake into the existing reviewed catalogue format.

No network, provider, WordPress or accounting access. Drafts and snapshots live
under the checkout's ignored private/document-library directory. Only the
explicit local publish command creates a reviewed *offline* catalogue.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import unicodedata

from catalogue import (CLAUSE_LABEL, FOLIO, LABEL_COMPONENT, PAGE_MARKER, SPAN_FIELDS, checked_chars,
                       line_offsets, printed_label, span_lines)

# The existing catalogue's identifiers, range and evidence limits are reused.
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z')
HEADING = re.compile(r'^\s*(?:#{1,6}\s+)?(?:(?:Article|Clause|Section)\s+)?([A-Za-z]+\.\d+(?:\.\d+)*|\d+(?:\.\d+)+|\d+(?=\s+[-–—:]))(?:[ \t.:–—-]+|$)', re.I)
MAX_ORIGINAL = 32 * 1024 * 1024
MAX_TEXT = 5 * 1024 * 1024
MAX_METADATA = 4_000_000
MAX_PAGES = 1000
MAX_INDEX = 16 * 1024 * 1024
ARTICLE_ID = re.compile(r"[0-9]+[A-Z]?\Z")
PARAGRAPH_ID = re.compile(r"[0-9]+(?:\.[0-9]+)+\Z")
MAX_PASSAGES = 1000
PREVIEW_SNAPSHOT = re.compile(r'snapshot-preview-[a-f0-9]{32}\Z')
PREVIEW_MARKER = 'private-preview.json'
DELETION_STAGE = re.compile(r'\.deleting-([a-f0-9]{32})\Z')
CHUNKER_BASELINE = '4fd1490fe321d4c33202e638fc4aa6430d5a0e33'
CHUNKER_REVISION = 'd339c019ae72dc143088722c270615d3bf34e7e7'
CHUNKER_SHA256 = 'bf00222b815624d79f618426399fe2ff8beddc56b8cdb95cf774c0953d6b1ef8'
CHUNKER_PYPDF_VERSION = '7.2.0'
CHUNKER_SOURCES = frozenset({
    '904e8d247b93e35ad091f066d5b278cc68e103845b140bb675d32522ae6a26ef',
    'f5cb887f226b995691fb15fbb0e7d3b5241fa74cb9fab409cb07327b583b475e',
    'f17ee2e2d9bdfb0bf32e9c52dae7628799cbbc70e2439540eb9480a0b15cb25a',
    CHUNKER_SHA256,
})
_workspace_locks = threading.local()
LEGACY_ROW = frozenset('file_name article title chunk_type paragraph source_pdf page_start page_end text'.split())
SPAN_ROW = LEGACY_ROW | frozenset('chunk_id section_type occurrence part part_count source_start source_end line_start line_end section_label'.split())
SPAN_TEXT_FIELDS = LEGACY_ROW - {'page_start','page_end'} | {'chunk_id','section_type','section_label'}
SECTION_TYPES = frozenset('article front_matter document heading section chapter part title contents index definitions appendix addendum supplement duration table'.split())
INDEX_LABEL = re.compile(rf'{LABEL_COMPONENT}(?:[.-]{LABEL_COMPONENT})*\Z', re.I)
NESTED_SUFFIX = r'(?:[ \t]*\([A-Za-z0-9]+\))+'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


class EmptyExtraction(ValueError):
    pass


def identifier(value):
    require(type(value) is str and ID.fullmatch(value), 'Invalid identifier')
    return value


def hash_bytes(data):
    return sha256(data).hexdigest()


def private_dir(path, *, create=False):
    path = Path(path).absolute()
    require(not any(p.is_symlink() for p in (path, *path.parents)), 'Unsafe directory path')
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            'Document directory must be owned by you and private (0700)')
    return path


def open_workspace_lock(workspace, name):
    fd = os.open(workspace/name, os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                info.st_nlink == 1 and not info.st_mode & 0o077, 'Unsafe workspace lock')
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def workspace_state_lock(workspace):
    locks = _workspace_locks.__dict__.setdefault('held', set())
    if workspace in locks:
        yield
        return
    fd = open_workspace_lock(workspace, '.state.lock')
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        locks.add(workspace)
        try:
            yield
        finally:
            locks.remove(workspace)
    finally:
        os.close(fd)


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_file(path, limit, *, allow_empty=False):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        before = os.fstat(f.fileno())
        require(stat.S_ISREG(before.st_mode) and (0 if allow_empty else 1) <= before.st_size <= limit,
                'Invalid file type or size')
        raw = f.read(limit + 1)
        after = os.fstat(f.fileno())
        require(len(raw) == before.st_size and (before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'File changed while reading')
    return raw


def write_file(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as f:
        f.write(data)


def write_json(path, value):
    write_file(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def decode_json(raw):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            require(k not in result, 'Duplicate JSON field')
            result[k] = v
        return result
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique)


def load_json(path):
    return decode_json(read_file(path, MAX_METADATA))


def source_lines(data):
    text = data.decode('utf-8')
    require(not any((ord(c) < 32 and c not in '\n\t') or 127 <= ord(c) <= 159 or c in '\u2028\u2029' for c in text),
            'Unsupported control character in extracted text')
    return text.splitlines(keepends=True)


def substantive(line, pdf):
    return bool(line.strip()) and not (pdf and PAGE_MARKER.fullmatch(line.strip()))


def chunker_pages(data, folios=()):
    """Use the full extraction's page markers, not the coarse index page ranges.

    Contiguous markers are necessary for this initial pypdf workflow. They are
    extractor-reported physical pages, not an independent proof of PDF completeness.
    """
    lines = source_lines(data)
    folios = set(folios)
    marks = [(i, int(m[1])) for i, line in enumerate(lines, 1)
             if (m := PAGE_MARKER.fullmatch(line.strip()))]
    require(marks and marks[0][0] == 1 and len(marks) <= MAX_PAGES and
            [page for _, page in marks] == list(range(1, len(marks)+1)),
            'Missing or noncontiguous Contract Chunker page markers; review the extraction')
    pages = []
    for i, (first, page) in enumerate(marks):
        last = marks[i+1][0]-1 if i+1 < len(marks) else len(lines)
        pages.append({'page':page, 'lines':[first,last],
                      'blank':not any(n not in folios and substantive(lines[n-1], True)
                                      for n in range(first,last+1))})
    if not any(not page['blank'] for page in pages):
        raise EmptyExtraction('No usable extracted text. Check for scanned or folio-only pages')
    return pages


def extraction_pages(data, source):
    provenance = source.get('chunker')
    if 'chunker' not in source:
        return chunker_pages(data)
    require(type(provenance) is dict and set(provenance)=={'revision','sha256','extractor','pypdf_version','folio_lines'}
            and type(provenance['sha256']) is str and re.fullmatch(r'[a-f0-9]{64}',provenance['sha256'])
            and provenance['extractor']=='pypdf' and provenance['pypdf_version']==CHUNKER_PYPDF_VERSION,
            'Invalid Chunker provenance')
    folios = provenance['folio_lines']
    if provenance['sha256'] not in CHUNKER_SOURCES:
        require(provenance['revision'] is None and folios is None, 'Unrecognized Chunker source')
        return chunker_pages(data)
    # Older drafts recorded the patch baseline even for the final script bytes.
    require(provenance['revision']==CHUNKER_BASELINE or
            (provenance['revision']==CHUNKER_REVISION and provenance['sha256']==CHUNKER_SHA256),
            'Invalid Chunker revision')
    lines = source_lines(data)
    require(type(folios) is list and all(type(n) is int and 1 <= n <= len(lines) for n in folios)
            and folios == sorted(set(folios)) and all(FOLIO.fullmatch(lines[n-1].strip()) for n in folios),
            'Invalid folio lines')
    pages = chunker_pages(data, folios)
    require('flagged_pages' in source or set(folios)<=page_edge_lines(lines,pages), 'Folios must occur at page edges')
    return pages


def page_edge_lines(lines, pages):
    edges = set()
    for page in pages:
        first, last = page['lines']
        body = [n for n in range(first+1,last+1) if lines[n-1].strip()]
        if body:
            edges.update((body[0],body[-1]))
    return edges


class Extraction:
    """Unicode offsets into the exact retained extraction."""

    def __init__(self, data, pages, folios=()):
        self.lines = source_lines(data)
        self.text = data.decode('utf-8')
        self.offsets = line_offsets(self.lines)
        self.pages = pages
        self.page_starts = [p['lines'][0] for p in pages]
        excluded = set(folios) | {p['lines'][0] for p in pages if p['page'] is not None}
        self.active = [i for i, line in enumerate(self.lines)
                       if i+1 not in excluded and line.strip()]
        self.active_starts = [self.offsets[i] for i in self.active]

    def substantive(self, start, end):
        if start >= end:
            return False
        first = max(0, bisect_right(self.active_starts, start)-1)
        last = bisect_left(self.active_starts, end)
        return any(self.text[max(start,self.offsets[i]):min(end,self.offsets[i+1])].strip()
                   for i in self.active[first:last] if self.offsets[i+1] > start)

    def physical_pages(self, start, end):
        first, last = span_lines(self.offsets, start, end)
        return [p['page'] for p in self.pages[bisect_right(self.page_starts, first)-1:bisect_right(self.page_starts, last)]
                if self.substantive(max(start,self.offsets[p['lines'][0]-1]), min(end,self.offsets[p['lines'][1]]))]


def pages_for_span(lines, pages, first, last):
    # A trailing page marker or blank page alone must not widen a citation.
    return [p['page'] for p in pages if p['page'] is not None
            and p['lines'][0] <= last and p['lines'][1] >= first
            and any(substantive(line, True) for line in
                    lines[max(p['lines'][0], first)-1:min(p['lines'][1], last)])]


def chunker_proposals(data, index, source_name, *, pages=None, provenance=None):
    rows = [decode_json(line) for line in index.splitlines() if line.strip()]
    if not rows:
        raise EmptyExtraction('No usable Chunker records. Check for scanned or folio-only pages')
    require(len(rows)<=5000, 'Invalid Contract Chunker record count')
    folios = provenance.get('folio_lines') if provenance else None
    if all(type(row) is dict and set(row) == LEGACY_ROW for row in rows):
        require(folios is None, 'Expected span-based Chunker export')
        return legacy_proposals(data, rows, source_name)
    require(all(type(row) is dict and set(row) == SPAN_ROW for row in rows), 'Invalid or mixed Chunker record format')
    extraction = Extraction(data, pages or chunker_pages(data), folios or ())
    return span_proposals(extraction, rows, source_name, folios is not None)


def legacy_proposals(data, rows, source_name):
    """Map the existing JSONL chunks to exact full-extraction line ranges.

    Synthetic paragraph headers and coarse page fields are never used as evidence.
    Ambiguous or overlapping matches are review issues, not guessed citations.
    All remaining substantive lines receive separately labelled review ranges.
    """
    lines = [line.rstrip('\n') for line in source_lines(data)]
    by_first = defaultdict(list)
    for n, line in enumerate(lines, 1):
        by_first[line].append(n)
    keys = LEGACY_ROW
    issues = []
    for n, row in enumerate(rows, 1):
        require(type(row) is dict and set(row) == keys and
                all(type(row[k]) is str for k in keys - {'page_start','page_end'}) and
                row['source_pdf'] == source_name and ARTICLE_ID.fullmatch(row['article']) and
                row['chunk_type'] in ('article','paragraph') and row['text'].strip() and
                (row['paragraph'] == '' if row['chunk_type'] == 'article' else PARAGRAPH_ID.fullmatch(row['paragraph'])) and
                all(type(row[k]) is int for k in ('page_start','page_end')),
                'Invalid Contract Chunker index record or source filename mismatch')
    counts = Counter(row['chunk_type'] for row in rows)
    require(counts['article'] > 0, 'No article records in Contract Chunker index')
    def issue(n, reason):
        row = rows[n-1]
        issues.append({'record':n,'article':row['article'],'paragraph':row['paragraph'],'reason':reason})
    def locate(body, scopes):
        body = body.strip().split('\n')
        hits = set()
        for first in by_first.get(body[0], []):
            last = first+len(body)-1
            if any(a <= first <= last <= b for a,b in scopes) and lines[first-1:last] == body:
                hits.add((first,last))
        return sorted(hits)
    def disjoint(candidates):
        # Discard all overlapping candidates, retaining their text for review gaps.
        candidates.sort()
        bad = set()
        for i, (first,last,n) in enumerate(candidates):
            for a,b,m in candidates[i+1:]:
                if a > last: break
                bad.update((n,m))
        for n in sorted(bad): issue(n,'overlapping source ranges')
        return [c for c in candidates if c[2] not in bad]
    articles = []
    for n,row in enumerate(rows,1):
        if row['chunk_type'] != 'article': continue
        hits = locate(row['text'], [(1,len(lines))])
        if len(hits) != 1: issue(n,'article not uniquely located'); continue
        articles.append((*hits[0],n))
    articles = disjoint(articles)
    scopes = defaultdict(list)
    for a,b,n in articles: scopes[rows[n-1]['article']].append((a,b,n))
    paragraphs = defaultdict(list)
    for n,row in enumerate(rows,1):
        if row['chunk_type'] != 'paragraph': continue
        prefix = f"# Article {row['article']} — {row['title'] or 'Untitled'}\n\n## Paragraph {row['paragraph']}\n\n"
        if not row['text'].startswith(prefix): issue(n,'unexpected generated paragraph header'); continue
        candidates = scopes[row['article']]
        hits = locate(row['text'][len(prefix):], [(a,b) for a,b,_ in candidates])
        if len(hits) != 1: issue(n,'paragraph not uniquely located within its article'); continue
        a,b = hits[0]
        owner = next(k for x,y,k in candidates if x<=a<=b<=y)
        paragraphs[owner].append((a,b,n))
    proposed, gaps = [], []
    gap_number = 0
    def add(first,last,label,kind):
        if first>last or not any(substantive(line, True) for line in lines[first-1:last]): return
        proposed.append({'locator':label,'lines':[first,last],'references':[]})
        if kind == 'unassigned':
            gaps.append({'locator':label,'lines':[first,last]})
    def outside(first,last):
        nonlocal gap_number
        if first<=last and any(substantive(line, True) for line in lines[first-1:last]):
            gap_number+=1; add(first,last,f'unassigned-{gap_number}','unassigned')
    pos=1; mapped_paragraphs=0
    for a,b,n in articles:
        outside(pos,a-1)
        article=rows[n-1]['article']
        paras=disjoint(paragraphs[n]); mapped_paragraphs+=len(paras)
        if not paras:
            add(a,b,f'article-{article}','article')
        else:
            cursor=a; context=0
            for x,y,k in paras:
                context+=1; add(cursor,x-1,f'article-{article}-context-{context}','context')
                add(x,y,rows[k-1]['paragraph'],'paragraph')
                cursor=y+1
            context+=1; add(cursor,b,f'article-{article}-context-{context}','context')
        pos=b+1
    outside(pos,len(lines))
    labels = Counter(p['locator'].casefold() for p in proposed)
    duplicates = sorted(k for k,v in labels.items() if v>1)
    sequence=Counter()
    for p in proposed:
        key=p['locator'].casefold()
        if labels[key]>1:
            # No ambiguous bare locator is silently selected as the correct clause.
            sequence[key]+=1; p['locator']+=f'-review-{sequence[key]}'
    report = {'article_records':counts['article'],'paragraph_records':counts['paragraph'],
              'mapped_articles':len(articles),'mapped_paragraphs':mapped_paragraphs,
              'unmapped_or_conflicting_records':len(issues),'record_issues':issues,
              'duplicate_locator_labels':duplicates,
              'duplicate_index_filenames':sum(v-1 for v in Counter((r['chunk_type'],r['file_name']) for r in rows).values() if v>1),
              'unassigned_ranges':gaps}
    return proposed, report


def valid_rendering(row, body):
    """Check the export wrapper without treating any of it as evidence."""
    kind, article, title = row['chunk_type'], row['article'], row['title']
    if kind == 'article':
        prefix = f"# Article {article} — {title or 'Untitled'}\n\n" if row['part'] > 1 else ''
    elif kind == 'paragraph':
        parent = f"Article {article} — {title or 'Untitled'}" if article else title
        section = row['section_label']
        if not article and section and section.casefold() != title.casefold():
            parent = f'{section} — {title}'
        prefix = f"# {parent}\n\n## Paragraph {row['paragraph']}\n\n"
    else:
        prefix = f'# {title}\n\n'
    rendered = row['text']
    if rendered == body:
        return True
    for header in ('', prefix):
        if not rendered.startswith(header):
            continue
        if fence := re.match(r'(~{3,})text\n', rendered[len(header):]):
            closing = ('' if body.endswith('\n') else '\n') + fence[1] + '\n'
            if rendered == header + fence[0] + body + closing:
                return True
    return False


def span_proposals(source, rows, source_name, trusted_pages):
    base, paragraphs = [], []
    seen, current = set(), None
    counts = Counter(row['chunk_type'] for row in rows if type(row['chunk_type']) is str)
    occurrence = Counter()
    boundary_source = source
    if not trusted_pages:
        # An independent export doesn't identify folio positions. Tolerate
        # skipped edge numerals when checking continuations, but index them.
        possible_folios = {n for n in page_edge_lines(source.lines,source.pages) if FOLIO.fullmatch(source.lines[n-1].strip())}
        boundary_source = Extraction(source.text.encode('utf-8'),source.pages,possible_folios)
    for row in rows:
        kind, article, paragraph = (row[k] for k in ('chunk_type','article','paragraph'))
        require(all(type(row[k]) is str for k in SPAN_TEXT_FIELDS) and
                row['source_pdf']==source_name and kind in ('article','paragraph','supplement') and
                row['section_type'] in SECTION_TYPES and
                (not article or INDEX_LABEL.fullmatch(article)) and
                (bool(article)==(row['section_type']=='article')) and
                (bool(paragraph)==(kind=='paragraph')) and (not paragraph or INDEX_LABEL.fullmatch(paragraph)) and
                (kind=='paragraph' or (kind=='article')==bool(article)) and
                re.fullmatch(r'(?:article|section)-[a-zA-Z0-9-]+',row['chunk_id']) and
                row['file_name']==row['chunk_id']+'.md' and row['chunk_id'] not in seen,
                'Invalid span record or source filename mismatch')
        seen.add(row['chunk_id'])
        require(all(type(row[k]) is int for k in SPAN_ROW-SPAN_TEXT_FIELDS) and 1<=row['part']<=row['part_count']<=len(rows) and
                row['occurrence']>=1, 'Invalid Chunker part metadata')
        start, end = checked_chars([row['source_start'],row['source_end']], source.offsets,
                                   [row['line_start'],row['line_end']])
        start_index = bisect_right(source.active_starts,start)-1
        end_index = bisect_left(source.active_starts,end)-1
        require(start_index>=0 and end_index>=0, 'Span starts before extracted content')
        actual = [bisect_right(source.page_starts,source.active[i]+1) for i in (start_index,end_index)]
        reported = [row['page_start'],row['page_end']]
        if actual!=reported and not trusted_pages:
            active = boundary_source.active_starts
            alternative = [bisect_right(active,start)-1,bisect_left(active,end)-1]
            if min(alternative)>=0:
                actual = [bisect_right(source.page_starts,boundary_source.active[i]+1) for i in alternative]
        require(actual==reported, 'Chunk pages disagree with span')
        require(valid_rendering(row,source.text[start:end]), 'Chunk text disagrees with its source span')

        parent_metadata = (article,row['section_type'],row['section_label'],row['title'])
        fields = (kind,paragraph,row['occurrence'],row['part_count'],parent_metadata)
        if row['part']==1:
            require(current is None or current['part']==current['count'], 'Missing Chunker continuation')
            require(source.offsets[row['line_start']-1]==start, 'First part must start at a source line')
            key = (kind, article.upper() or row['section_label'].casefold() or row['title'].casefold(),
                   paragraph.upper(), row['section_type'])
            occurrence[key]+=1
            require(row['occurrence']==occurrence[key], 'Invalid Chunker occurrence')
            label = paragraph or article
            if paragraph:
                heading = unicodedata.normalize('NFKC',source.lines[row['line_start']-1]).replace('\u00ad','').strip()
                heading = re.sub(r'^#{1,6}[ \t]+','',heading)
                label_key = unicodedata.normalize('NFKC',paragraph)
                match = re.match(rf'(?:(?:CLAUSE|PARAGRAPH)\s+)?{re.escape(label_key)}({NESTED_SUFFIX})?(?=$|\s|[.,;:()–—-])',heading,re.I)
                require(match is not None, 'Paragraph label disagrees with its source')
                if match[1]:
                    label += ''.join(match[1].split())
            if not label and row['section_label']:
                match = re.fullmatch(rf'(?:section|chapter|part|title) ({CLAUSE_LABEL})',row['section_label'],re.I)
                require(match, 'Invalid section label')
                label = match[1]
            designator = 'paragraph' if paragraph else row['section_type']
            current = {'id':f'{designator}-{start}', 'stem':row['chunk_id'], 'fields':fields, 'part':0,
                       'count':row['part_count'], 'end':start, 'label':printed_label(label or f'supplement-{start}')}
        require(current is not None and fields==current['fields'] and row['part']==current['part']+1 and
                row['chunk_id']==current['stem']+(f"--part-{row['part']}" if row['part']>1 else '') and
                current['end']<=start and not boundary_source.substantive(current['end'],start),
                'Invalid or incomplete Chunker continuation')
        current['part'], current['end'] = row['part'], end
        records = paragraphs if kind=='paragraph' else base
        records.append((start,end,current['id'],current['label'],parent_metadata))
    require(current is not None and current['part']==current['count'] and base, 'Missing Chunker base record or continuation')
    for records in (base,paragraphs):
        records.sort()
        require(all(x[1]<=y[0] for x,y in zip(records,records[1:])), 'Overlapping records of the same layer')

    # Give each character to the more specific paragraph where one exists.
    # Each base group still contributes its actual heading and uncovered text.
    proposed, gaps, parents, owners = [], [], {}, {}

    def propose(start, end, group, label):
        if not source.substantive(start,end):
            return None
        item = {'locator':f'span-{start}', 'label':label, 'group':group, 'chars':[start,end],
                'lines':span_lines(source.offsets,start,end), 'references':[]}
        proposed.append(item)
        return item

    def unassigned(start, end):
        if not source.substantive(start,end):
            return
        require(not trusted_pages, 'Span export omits substantive source')
        while start < end:
            line = bisect_right(source.offsets,start)-1
            cutoff = min(end,start+12000,source.offsets[min(line+201,len(source.lines))])
            if item := propose(start,cutoff,f'unassigned-{start}',f'unassigned-{len(gaps)+1}'):
                gaps.append({'locator':item['locator'],'lines':item['lines']})
            start = cutoff

    starts = [p[0] for p in paragraphs]
    base_starts = [p[0] for p in base]
    for start,end,group,label,metadata in paragraphs:
        index = bisect_right(base_starts,start)-1
        require(index>=0 and base[index][1]>start, 'Paragraph is outside its parent')
        owner = base[index][2]
        covered = start
        for first,last,parent,_,parent_metadata in base[index:bisect_left(base_starts,end)]:
            require(parent==owner and metadata==parent_metadata and not boundary_source.substantive(covered,first),
                    'Paragraph crosses parent boundary or uncovered source')
            covered = last
        require(covered>=end, 'Paragraph ends outside its parent')
        if item := propose(start,end,group,label):
            owners[item['locator']] = owner
    cursor = 0
    for start,end,group,label,_ in base:
        unassigned(cursor,start)
        remaining = start
        left = max(0,bisect_right(starts,start)-1)
        for first,last,*_ in paragraphs[left:bisect_left(starts,end)]:
            if last<=start:
                continue
            if item := propose(remaining,first,group,label):
                parents.setdefault(group,item['locator'])
            remaining = last
        if item := propose(remaining,end,group,label):
            parents.setdefault(group,item['locator'])
        cursor = end
    unassigned(cursor,len(source.text))
    proposed.sort(key=lambda p:p['chars'])
    groups_by_label = defaultdict(set)
    for item in proposed:
        groups_by_label[item['label'].casefold()].add(item['group'])
        if parent := parents.get(owners.get(item['locator'])):
            item['references'] = [parent]
    duplicates = sorted(label for label,groups in groups_by_label.items() if len(groups)>1)
    return proposed, {'article_records':counts['article'],'paragraph_records':counts['paragraph'],
                      'supplement_records':counts['supplement'],'mapped_articles':counts['article'],
                      'mapped_paragraphs':counts['paragraph'],'unmapped_or_conflicting_records':0,
                      'record_issues':[],'duplicate_locator_labels':duplicates,
                      'duplicate_index_filenames':0,'unassigned_ranges':gaps}


def suggest_passages(data):
    lines = data.decode('utf-8').splitlines(keepends=True)
    marks = [(i, match[1]) for i, line in enumerate(lines, 1) if (match := HEADING.match(line))]
    if not marks or marks[0][0] > 1:
        marks.insert(0, (1, 'preamble' if marks else 'document'))
    result, used = [], set()
    for i, (start, label) in enumerate(marks):
        end = marks[i+1][0]-1 if i+1 < len(marks) else len(lines)
        if not ''.join(lines[start-1:end]).strip():
            continue
        locator, suffix = label, 2
        while locator.casefold() in used:
            locator = f'{label}-{suffix}'; suffix += 1
        used.add(locator.casefold())
        result.append({'locator':locator,'lines':[start,end],'references':[]})
    return result


def passage_size(passage, lines):
    first, last = passage['lines']
    if 'chars' in passage:
        start, end = passage['chars']
        return end-start
    return sum(map(len,lines[first-1:last]))


def oversized_passage(passage, lines):
    first, last = passage['lines']
    return last-first>200 or passage_size(passage,lines)>12000


def span_extraction(data, source, pages):
    return Extraction(data,pages,source.get('chunker',{}).get('folio_lines') or ())


def checked_span_passages(passages, extraction, revision, *, publish=False, draft_view=False):
    require(type(passages) is list and 1<=len(passages)<=MAX_PASSAGES, 'Invalid passage count')
    last, ids, groups, checked = 0, set(), {}, []
    for p in passages:
        require(type(p) is dict and set(p)=={'locator','lines','references'}|SPAN_FIELDS,'Invalid span passage fields')
        identity = identifier(p['locator'])
        require(identity.casefold() not in ids, 'Duplicate passage identity')
        ids.add(identity.casefold())
        label = None if p['label'] is None else printed_label(p['label'])
        group = identifier(p['group'])
        require(groups.setdefault(group,label)==label, 'Inconsistent continuation labels')
        start,end = checked_chars(p['chars'],extraction.offsets,p['lines'])
        require(start>=last, 'Overlapping character spans')
        require(not extraction.substantive(last,start), 'Substantive source characters are not indexed')
        require(extraction.substantive(start,end), 'Empty span passage')
        last = end
        refs = p['references']
        require(type(refs) is list and len(refs)<=2 and all(identifier(ref)!=identity for ref in refs) and
                len(refs)==len(set(refs)),
                'Invalid context reference')
        if publish:
            require(not oversized_passage(p,extraction.lines), 'Passage must be split within catalogue limits')
        if publish or draft_view:
            checked.append({**p,'sha256':hash_bytes(extraction.text[start:end].encode('utf-8')),
                            'references':[revision+':'+ref for ref in refs]})
    require(not extraction.substantive(last,len(extraction.text)), 'Substantive source characters are not indexed')
    available = {p['locator']:p for p in passages}
    require(all(ref in available and not available[ref]['references']
                for p in passages for ref in p['references']), 'Missing or chained context passage')
    return checked


def flagged_pages(source):
    """Keep original extraction warnings even after text is transcribed."""
    flagged = source.get('flagged_pages', [])
    require(type(flagged) is list and all(type(n) is int and 1<=n<=len(source['pages']) for n in flagged)
            and flagged==sorted(set(flagged)) and (not flagged or source['original'].endswith('.pdf')),
            'Invalid flagged page inventory')
    return sorted(set(flagged) | {p['page'] for p in source['pages'] if p['blank']})


def edit_segments(extraction, source, start, end):
    """Separate editable text from physical markers and excluded printed folios."""
    reserved = set(source.get('chunker', {}).get('folio_lines') or ())
    for page in extraction.pages:
        if page['page'] is not None:
            reserved.add(page['lines'][0])
        first, last = page['lines']
        left = max(start, extraction.offsets[first-1])
        right = min(end, extraction.offsets[last])
        for line in sorted(n for n in reserved if first<=n<=last):
            fixed_start, fixed_end = extraction.offsets[line-1:line+1]
            if fixed_end<=left or fixed_start>=right:
                continue
            if left<fixed_start and extraction.text[left:fixed_start].strip():
                yield page['page'], left, fixed_start
            left = fixed_end
        if left<right and extraction.text[left:right].strip():
            yield page['page'], left, right


def revise_text(source, passages, extraction, change):
    """Splice reviewed wording and map all surviving character boundaries."""
    from copy import deepcopy
    from secrets import token_hex
    source, passages = deepcopy(source), deepcopy(passages)
    require('span_format' in source, 'Passage corrections require validated character ranges')
    source['flagged_pages'] = flagged_pages(source)
    action = change['op']
    index = change['index']
    pdf = source['original'].endswith('.pdf')
    require(type(index) is int and (-1 if action=='add' else 0)<=index<len(passages), 'Invalid passage')
    def wording(value):
        require(type(value) is str, 'Invalid passage wording')
        text = value.replace('\r\n','\n').replace('\r','\n')
        lines = source_lines(text.encode('utf-8'))
        require(not pdf or not any(PAGE_MARKER.fullmatch(line.strip()) for line in lines),
                'Use the shown physical page fields. PDF page markers cannot be entered as wording')
        return text

    if action=='add':
        page = change['page']
        require(type(page) is int and 1<=page<=len(extraction.pages), 'Invalid source page')
        first, last = extraction.pages[page-1]['lines']
        offset = extraction.offsets[last] if index==-1 else passages[index]['chars'][1]
        require(extraction.offsets[first-1]<offset<=extraction.offsets[last], 'Select a passage ending on this page')
        folios = set(source.get('chunker', {}).get('folio_lines') or ())
        if index==-1 and last in folios:
            offset = extraction.offsets[last-1]
        text = wording(change['text'])
        require(text.strip(), 'Enter wording transcribed from the original')
        if offset and extraction.text[offset-1]!='\n':
            text = '\n'+text
        if not text.endswith('\n'):
            text += '\n'
        splices = [(offset, offset, text)]
        identity = 'review-'+token_hex(8)
        label = printed_label(change['locator']) if change['locator'] else None
    else:
        part = passages[index]
        segments = list(edit_segments(extraction,source,*part['chars']))
        require(segments, 'No editable wording')
        if action=='remove':
            require(len(passages)>1, 'Keep at least one passage or delete the document')
            passages.pop(index)
            for p in passages:
                p['references'] = [ref for ref in p['references'] if ref!=part['locator']]
            splices = [(start,end,'') for _,start,end in segments]
        else:
            values = change['texts']
            require(type(values) is list and len(values)==len(segments), 'The source page mapping changed')
            splices = []
            for (_,start,end), value in zip(segments,values):
                corrected = wording(value)
                old = extraction.text[start:end]
                if corrected and old.endswith('\n') and not corrected.endswith('\n'):
                    corrected += '\n'
                splices.append((start,end,corrected))
    if action=='add':
        spanning = next((p for p in passages if p['chars'][0]<offset<p['chars'][1]),None)
        if spanning is not None:
            require(index==-1 and pdf and extraction.pages[page-1]['blank'],
                    'Choose an insertion point between passages')
            left,right = spanning['chars']
            if not extraction.substantive(left,offset):
                spanning['chars'] = [offset,right]
            elif not extraction.substantive(offset,right):
                spanning['chars'] = [left,offset]
            else:
                continuation = dict(spanning,locator='review-'+token_hex(8),chars=[offset,right])
                spanning['chars'] = [left,offset]
                passages.insert(passages.index(spanning)+1,continuation)
    chunks, cursor = [], 0
    for start,end,text in splices:
        chunks.extend((extraction.text[cursor:start],text))
        cursor = end
    chunks.append(extraction.text[cursor:])
    data = ''.join(chunks).encode('utf-8')
    require(0<len(data)<=MAX_TEXT, 'Corrected extraction exceeds storage limits')
    lines = source_lines(data)
    offsets = line_offsets(lines)
    def move(position, *, right=False):
        return position + sum(len(value)-(end-start) for start,end,value in splices
                              if end<position or end==position and (start<end or right))

    if 'chunker' in source and source['chunker']['folio_lines'] is not None:
        source['chunker']['folio_lines'] = [
            bisect_right(offsets, move(extraction.offsets[n-1],right=True))
            for n in source['chunker']['folio_lines']]
    source['pages'] = extraction_pages(data,source) if pdf else [{'page':None,'lines':[1,len(lines)],'blank':False}]
    require(len(source['pages'])==len(extraction.pages), 'Physical page inventory changed')
    source['text_sha256'] = hash_bytes(data)
    for part in passages:
        start,end = part['chars']
        start,end = move(start,right=True),move(end)
        require(start<end, 'Use Remove passage to remove all of its wording')
        part.update(chars=[start,end],lines=span_lines(offsets,start,end))
    if action=='add':
        end = offset+len(text)
        passages.append(dict(locator=identity,label=label,group=identity,chars=[offset,end],
                             lines=span_lines(offsets,offset,end),references=[]))
        passages.sort(key=lambda p:p['chars'][0])
    return data, source, passages


def draft(workspace, source, document, revision, title, collection, authority, effective_from, *, chunks=None, whole=False, extracted_pdf=None, provenance=None):
    workspace = private_dir(workspace)
    for value in (document, revision, collection): identifier(value)
    require(authority in ('normative','interpretive'), 'Invalid authority')
    require(type(title) is str and 0 < len(title.strip()) <= 200, 'Invalid title')
    source = Path(source).absolute()
    kind = source.suffix.lower()
    require(kind in ('.pdf','.txt','.md'), 'Supported sources: PDF, UTF-8 TXT or Markdown')
    raw = read_file(source, MAX_ORIGINAL)
    require((kind == '.pdf') == raw.startswith(b'%PDF-'), 'File extension/content mismatch')
    require(type(whole) is bool and ((kind == '.pdf' and whole and chunks is None and type(extracted_pdf) is bytes) or (kind == '.pdf' and not whole and chunks is not None and extracted_pdf is None) or (kind != '.pdf' and chunks is None and extracted_pdf is None)), 'PDF drafts require existing Contract Chunker output (--chunks) or whole-document extraction; TXT/Markdown do not')
    require(not revision.startswith('snapshot-'), 'Revision uses reserved snapshot prefix')
    target = workspace / revision
    require(not target.exists() and not target.is_symlink(), 'Revision already exists')
    temp = Path(tempfile.mkdtemp(prefix='.draft-', dir=workspace))
    try:
        original = temp / ('original' + kind)
        write_file(original, raw)
        extra = {}; report = None
        if kind == '.pdf' and whole:
            data = extracted_pdf
            require(len(data)<=MAX_TEXT, 'No usable text or catalogue size limit exceeded')
            pages = chunker_pages(data)
            proposed = [{'locator':'document','lines':[1,len(source_lines(data))],'references':[]}]
            extra['processing'] = 'whole'
        elif kind == '.pdf':
            chunk_dir = private_dir(chunks)
            data = read_file(chunk_dir/'00_full_extracted.md', MAX_TEXT)
            if provenance is not None:
                extra['chunker'] = provenance
            pages = extraction_pages(data,extra)
            index = read_file(chunk_dir/'contract_chunks.jsonl', MAX_INDEX, allow_empty=True)
            proposed, report = chunker_proposals(data,index,source.name,pages=pages,provenance=provenance)
            require(proposed, 'Span export produced no passages')
            if 'chars' in proposed[0]:
                extra['span_format'] = 1
                checked_span_passages(proposed,span_extraction(data,extra,pages),revision)
            write_file(temp/'contract_chunks.jsonl', index)
            extra['chunker_index_sha256'] = hash_bytes(index)
            write_json(temp/'chunker-report.json', report)
        else:
            data = raw.decode('utf-8').replace('\r\n','\n').replace('\r','\n')
            if not data.endswith('\n'): data+='\n'
            data=data.encode('utf-8')
            require(len(data)<=MAX_TEXT and data.strip(), 'No usable text or catalogue size limit exceeded')
            pages=[{'page':None,'lines':[1,len(source_lines(data))],'blank':False}]
            proposed=([{"locator":"document","lines":[1,len(source_lines(data))],"references":[]}] if whole else suggest_passages(data))
            if whole: extra["processing"] = "whole"
        write_file(temp/'source.md', data)
        write_json(temp/'source.json', {'original':original.name, 'original_sha256':hash_bytes(raw),
            'text_sha256':hash_bytes(data),'pages':pages,**extra})
        write_json(temp/'review.json', {'document':document,'revision':revision,'title':title,
            'collections':[collection],'audiences':['member'],'applicability':{},'state':'draft',
            'authority':authority,'effective_from':effective_from,'effective_to':None,
            'passages':proposed,'reviewed_blank_pages':[]})
        # Local one-operator workflow. Never overwrite an existing nonempty revision directory.
        require(not target.exists(), 'Revision already exists')
        temp.rename(target)
    finally:
        if temp.exists(): shutil.rmtree(temp)
    lines = data.decode('utf-8').splitlines(keepends=True)
    summary = {'revision':revision,'state':'draft','reported_pdf_pages':len(pages) if kind == '.pdf' else None,
            'blank_pages':[p['page'] for p in pages if p['blank']], 'suggested_passages':len(proposed),
            'passage_limit':MAX_PASSAGES,
            'oversized_suggestions':sum(oversized_passage(p,lines) for p in proposed)}
    if provenance and provenance['folio_lines'] is not None:
        summary['folio_only_pages'] = [p['page'] for p in pages if p['blank'] and
                                       any(p['lines'][0]<=n<=p['lines'][1] for n in provenance['folio_lines'])]
    if report is not None:
        summary.update({k:v for k,v in report.items() if k not in ('record_issues','unassigned_ranges','duplicate_locator_labels')})
        summary['unassigned_ranges']=len(report['unassigned_ranges'])
        summary['duplicate_locator_labels']=len(report['duplicate_locator_labels'])
    return summary


def reviewed_document(workspace, revision, *, review=None, draft_view=False):
    directory = private_dir(workspace / identifier(revision))
    if review is None:
        review = load_json(directory/'review.json')
    source = load_json(directory/'source.json')
    require(type(review) is dict and set(review)-{'correction_base'} == set('document revision title collections audiences applicability state authority effective_from effective_to passages reviewed_blank_pages'.split()), 'Invalid review fields')
    require(review['revision'] == revision and review['state'] == ('draft' if draft_view else 'published'), 'Explicit reviewed publication state required')
    require(type(source) is dict and source.get('original') in ('original.pdf','original.txt','original.md'), 'Invalid source record')
    pdf=source['original']=='original.pdf'
    whole=source.get('processing')=='whole'
    expected_keys={'original','original_sha256','text_sha256','pages'} | ({'processing'} if whole else {'chunker_index_sha256'} if pdf else set())
    span_format = type(source.get('span_format')) is int and source['span_format']==1
    if pdf and not whole and 'chunker' in source:
        expected_keys.add('chunker')
    if 'flagged_pages' in source:
        expected_keys.add('flagged_pages')
    if span_format and (pdf and not whole or 'flagged_pages' in source):
        expected_keys.add('span_format')
    require(set(source)==expected_keys,'Invalid source record')
    original = read_file(directory/source['original'], MAX_ORIGINAL)
    data = read_file(directory/'source.md', MAX_TEXT)
    require(hash_bytes(original)==source['original_sha256'] and hash_bytes(data)==source['text_sha256'], 'Original or extraction changed; create a new revision')
    lines = data.decode('utf-8').splitlines(keepends=True)
    page_map = source['pages']
    if pdf:
        if not whole:
            require(hash_bytes(read_file(directory/'contract_chunks.jsonl',MAX_INDEX))==source['chunker_index_sha256'], 'Chunk index changed; create a new revision')
        require(page_map==extraction_pages(data,source),'Page map differs from retained extraction')
    require(type(page_map) is list and 1 <= len(page_map) <= MAX_PAGES, 'Invalid page map')
    pos = 1
    for i, p in enumerate(page_map, 1):
        require(type(p) is dict and set(p) == {'page','lines','blank'} and p['page'] == (i if source['original']== 'original.pdf' else None), 'Invalid page identity')
        span = p['lines']
        require(type(span) is list and len(span)==2 and all(type(v) is int for v in span) and span[0]==pos and pos<=span[1]<=len(lines), 'Invalid page lines')
        require(type(p['blank']) is bool and (pdf or not p['blank']), 'Invalid blank page flag')
        pos = span[1]+1
    require(pos == len(lines)+1 and (source['original']=='original.pdf' or len(page_map)==1), 'Incomplete page mapping')
    blanks = flagged_pages(source)
    require(draft_view or review['reviewed_blank_pages'] == blanks, 'Blank PDF pages require explicit manual review')
    passages = review['passages']
    require(type(passages) is list and 1 <= len(passages) <= MAX_PASSAGES, 'Invalid passage count')
    doc = {k:v for k,v in review.items() if k not in ('reviewed_blank_pages','passages','correction_base')}
    doc.update(path=revision+'.md',sha256=source['text_sha256'])
    if span_format:
        doc['passages'] = checked_span_passages(passages, span_extraction(data,source,page_map), revision,
                                                publish=not draft_view, draft_view=draft_view)
        return doc, data, source
    occupied, locators, checked = set(), set(), []
    for p in passages:
        require(type(p) is dict and set(p) == {'locator','lines','references'}, 'Invalid passage fields')
        loc = identifier(p['locator']).casefold()
        require(loc not in locators, 'Duplicate locator'); locators.add(loc)
        span = p['lines']
        require(type(span) is list and len(span)==2 and all(type(v) is int for v in span), 'Invalid passage lines')
        first,last = span
        require(1 <= first <= last <= len(lines) and (draft_view or last-first <= 200), 'Passage must be reviewed and split within catalogue line limit')
        numbers = set(range(first,last+1))
        require(not occupied & numbers,'Overlapping passage lines'); occupied.update(numbers)
        excerpt = ''.join(lines[first-1:last])
        require(any(substantive(line,pdf) for line in lines[first-1:last]) and (draft_view or len(excerpt)<=12_000),'Empty or oversized passage')
        checked.append({**p,'sha256':hash_bytes(excerpt.encode('utf-8'))})
    require(all(i in occupied or not substantive(line,pdf) for i,line in enumerate(lines,1)), 'Nonblank source lines are not indexed; review passage coverage')
    doc['passages'] = checked
    return doc, data, {**source,'original_sha256':hash_bytes(original)}


def verify_corrected_source(directory, document, source):
    if 'flagged_pages' not in source:
        return
    require(source.get('span_format')==1,'Invalid corrected source format')
    data = read_file(directory/document['path'], MAX_TEXT)
    expected = extraction_pages(data,source) if source['original'].endswith('.pdf') else [
        {'page':None,'lines':[1,len(source_lines(data))],'blank':False}]
    require(expected==source['pages'],'Corrected page map differs from the extraction')
    flagged_pages(source)
    revision = document['revision']
    passages = []
    for p in document['passages']:
        require(all(ref.startswith(revision+':') for ref in p['references']), 'Invalid corrected context reference')
        passages.append({**{k:v for k,v in p.items() if k not in {'sha256','replaced_before'}},
                         'references':[ref.removeprefix(revision+':') for ref in p['references']]})
    checked_span_passages(passages,span_extraction(data,source,expected),revision,publish=True)


def verify_snapshot(directory, manifest, sources):
    from catalogue import Catalogue
    write_json(directory/'catalogue.json', manifest)
    write_json(directory/'source-map.json', sources)
    digest = hash_bytes(read_file(directory/'catalogue.json', MAX_METADATA))
    catalogue = Catalogue(directory, digest, allow_real=True)
    for document in manifest['documents']:
        verify_corrected_source(directory,document,sources[document['revision']])
    return digest, hash_bytes(read_file(directory/'source-map.json', MAX_METADATA)), catalogue
