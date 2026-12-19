"""On-demand document transport and scheduled worker; no HTTP or AI provider.

Only a trusted server-side caller may invoke this script. WordPress authorizes
requests before launching it. Configuration paths are server-owned, never
browser input. stdin: one bounded JSON header line and optional upload bytes.
stdout: one JSON reply line and optional original bytes. No private logging.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import document_intake as intake
from document_jobs import Queue, MAX_UPLOAD, MAX_RETAINED_ORIGINAL, MAX_INDEXED_REPLY, MAX_DOCUMENT_REPLY, CorrectionRefused, DraftDeletionRefused, StaleReview, check

MAX_HEADER = 64_000


def request(queue, header, data):
    check(type(header) is dict and set(header)=={'method','suffix','meta','bytes'})
    method,suffix,meta,count=(header[k] for k in ('method','suffix','meta','bytes'))
    check(type(count) is int and count==len(data) and count<=MAX_UPLOAD)
    check(type(method) is str and type(suffix) is str and len(suffix)<=80)
    if method=='POST' and suffix=='':
        return 202,queue.submit(meta,data),None
    if re.fullmatch(r'/[a-f0-9]{32}/review',suffix) and method=='POST' and data:
        check(type(meta) is dict and meta.get('op') in ('add','wording'))
        field = 'text' if meta['op']=='add' else 'texts'
        check(field not in meta)
        meta = dict(meta,**{field:intake.decode_json(data)})
        return 200,queue.edit(suffix.split('/')[1],meta),None
    check(not data)
    if suffix in ('/embedding-indexes', '/embedding-index-progress'):
        from embedding_index_jobs import request as local_index
        return 200, local_index(queue, method, meta, progress=suffix.endswith('-progress')), None
    if method == 'POST' and suffix == '/library-original':
        check(type(meta) is dict and set(meta) == {'collection','snapshot','revision'})
        result, raw = queue.library_original(**meta)
        return 200, result, raw
    if method == 'POST' and suffix == '/library':
        check(type(meta) is dict and set(meta) == {'collection','page'})
        return 200, queue.library_page(**meta), None
    if method == 'GET' and re.fullmatch(r'/drafts/[1-9][0-9]{0,5}', suffix):
        return 200, queue.draft_page(int(suffix.split('/')[-1])), None
    if method == 'POST' and suffix == '/published-original':
        evidence = queue.published_evidence(meta, reopen=True).get('evidence')
        if not evidence or not evidence['physical_pages']:
            return 404, {'error': 'not_found'}, None
        directory, _, sources, _ = queue._published_snapshot(meta['snapshot'])
        source = sources[evidence['revision_id']]
        raw = queue._verify_original(directory, source)
        if not raw.startswith(b'%PDF-') or evidence['original_sha256'] != source['original_sha256']:
            return 404, {'error': 'not_found'}, None
        return 200, {'sha256': source['original_sha256'], 'bytes': len(raw)}, raw
    if method=='POST' and suffix in ('/retrieve-published','/reopen-published'):
        return 200,queue.published_evidence(meta,reopen=suffix=='/reopen-published'),None
    tree = re.fullmatch(r'/([a-f0-9]{32})/tree/([0-9]{1,6})', suffix)
    if tree and method == 'GET':
        check(meta is None)
        return 200, queue.review_tree(tree[1], int(tree[2])), None
    match=re.fullmatch(r'/([a-f0-9]{32})(?:/(review)/([1-9][0-9]{0,3})|/(original|review|delete-draft|publish|document-view|correction))?',suffix)
    if method=='GET':
        check(meta is None)
        if suffix=='/published-deletion':return 200,{'job':queue.published_deletion()},None
        if suffix=='/published-scopes':return 200,queue.published_scopes(),None
        if suffix=='/editions':return 200,{'editions':queue.editions()},None
        if not match:return 404,{'error':'not_found'},None
        ident,kind,page,tail=match.groups()
        if tail=='original':
            raw,digest=queue.original(ident)
            return 200,{'sha256':digest,'bytes':len(raw)},raw
        if tail is not None:return 404,{'error':'not_found'},None
        return 200,(queue.review(ident,int(page)) if kind=='review' else queue.status(ident)),None
    if method=='POST' and match and match[4] in ('review','delete-draft','publish','document-view','correction'):
        check(type(meta) is dict and len(json.dumps(meta,ensure_ascii=False).encode('utf-8'))<=6144)
        if match[4]=='delete-draft' and 'snapshot' in meta:
            return 200,queue.remove_published(match[1],meta),None
        action={'document-view':queue.document_view,'publish':queue.publish,'review':queue.edit,
                'correction':queue.correction,'delete-draft':queue.delete_draft}[match[4]]
        return 200,action(match[1],meta),None
    return 404,{'error':'not_found'},None


def emit(code, data, raw=None, *, view=False):
    head=json.dumps({'code':code,'data':data},ensure_ascii=False,separators=(',',':')).encode('utf-8')+b'\n'
    if len(head)>(MAX_DOCUMENT_REPLY if view else MAX_INDEXED_REPLY):
        head=b'{"code":503,"data":{"error":"unavailable"}}\n';raw=None
    sys.stdout.buffer.write(head)
    if raw is not None:sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def main():
    os.umask(0o077)
    check(len(sys.argv)==4 and sys.argv[1] in ('--request','--read-archive','--work-one-locked'))
    mode,root,chunker=sys.argv[1:]
    check(Path(root).is_absolute() and Path(chunker).is_absolute())
    queue=None
    try:
        if mode == '--work-one-locked':
            try:queue=Queue(Path(root),Path(chunker),owner_fd=3)
            except BlockingIOError: return emit(200,{'busy':True,'processed':False})
            from embedding_index_jobs import run
            if run(queue):
                return emit(200, {'busy': False, 'processed': True})
            return emit(200,{'busy':False,'processed':queue.run_one()})
        import resource
        # The request process does not parse PDFs or spawn child workers.
        bound=max(MAX_RETAINED_ORIGINAL+MAX_INDEXED_REPLY,MAX_DOCUMENT_REPLY)
        resource.setrlimit(resource.RLIMIT_FSIZE,(bound,bound))
        queue=Queue(Path(root),Path(chunker),request_only=True)
        line=sys.stdin.buffer.readline(MAX_HEADER+1)
        check(0<len(line)<=MAX_HEADER and line.endswith(b'\n'))
        header=intake.decode_json(line)
        count=header.get('bytes') if type(header) is dict else None
        check(type(count) is int and 0<=count<=MAX_UPLOAD)
        data=sys.stdin.buffer.read(count+1)
        check(len(data)==count,'Invalid upload length')
        if mode == '--read-archive':
            check(header == {'method':'GET','suffix':'/published-scopes','meta':None,'bytes':0})
            return emit(200, queue.published_scopes(archive=True))
        emit(*request(queue,header,data),view=header['suffix'].endswith('/document-view'))
    except StaleReview:emit(409,{'error':'stale_review'})
    except CorrectionRefused as error:emit(409,{'error':str(error)})
    except DraftDeletionRefused:emit(409,{'error':'deletion_refused'})
    except (ValueError,UnicodeError,FileNotFoundError):emit(400,{'error':'invalid_request'})
    except Exception:emit(503,{'error':'unavailable'})
    finally:
        if queue is not None:queue.close()


if __name__=='__main__':
    try:main()
    except Exception:raise SystemExit(1) from None
