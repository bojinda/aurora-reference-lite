"""Portable snapshots of the managed assistant stores."""

from contextlib import nullcontext
from hashlib import file_digest, sha256
import json
import base64
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import document_intake as intake
import model_catalogue as models
from catalogue import Catalogue
from document_intake import private_dir, sync_directory, workspace_state_lock
from document_jobs import JOB, MAX_RETAINED_ORIGINAL, Queue
from embedding_index import Publication, Store
from embedding_ledger import EmbeddingLedger
from managed_backend import idle_data, require
from openai_embeddings import EmbeddingConfig, MODELS
from site_migration import (MIGRATION_RECONCILIATION, baseline_digest, export_ledger, require_empty_ledger,
                            require_empty_state, require_empty_workspace, require_omitted_ledger, export_history, ledger_totals)

INDEX = re.compile(r'([a-f0-9]{64})-([a-f0-9]{64})(?:-(contextual-v[12]))?\.bin\Z')
# Recognize the exact retired binary name without loading its inference runtime.
RETIRED_VECTOR = 'cec021a550c2fdeedfbc37470676757aa892086afd4d296694fbbc4f2168364a'
GENERATION = re.compile(r'[a-f0-9]{64}\Z')
DOCUMENT_LOCAL_STATE = {'.state.lock', '.worker.lock', '.minilm-index.json'}


def walk_error(error):
    raise error


def document_member(relative, directory):
    """The document owner's persisted job, revision and snapshot layouts."""
    parts = relative.split('/')
    root, *tail = parts
    if root == 'jobs':
        if not tail:
            return directory
        if not JOB.fullmatch(tail[0]):
            return False
        if len(tail) == 1:
            return directory
        return len(tail) == 2 and not directory and (
            tail[1] in {'meta.json', 'status.json', 'preview.json', 'descriptions.json',
                        'upload.pdf', 'upload.txt', 'upload.md'} or
            re.fullmatch(r'description-plan-[a-f0-9]{64}\.json', tail[1]))
    if root == 'published.json':
        return not tail and not directory
    if re.fullmatch(r'R-[a-f0-9]{32}', root):
        return directory if not tail else len(tail) == 1 and not directory and tail[0] in {
            'original.pdf', 'original.txt', 'original.md', 'source.json', 'source.md', 'review.json',
            'chunker-report.json', 'contract_chunks.jsonl'}
    if re.fullmatch(r'snapshot-(?:published-[a-f0-9]{64}|preview-[a-f0-9]{32})', root):
        return directory if not tail else len(tail) == 1 and not directory and (
            tail[0] in {'catalogue.json', 'source-map.json', 'private-preview.json', 'scope-policy.json'} or
            re.fullmatch(r'R-[a-f0-9]{32}(?:-original)?\.(?:md|pdf|txt)', tail[0]))
    return False


def shared_publication_file(relative):
    return re.fullmatch(r'snapshot-published-[a-f0-9]{64}/R-[a-f0-9]{32}(?:-original)?\.(?:md|pdf|txt)', relative)


def inventory(root, *, document_locks=False, omit_manifest=False, bundled_documents=False):
    """Walk the selected private workspace without following links."""
    private_dir(root)
    entries = {}
    digests = {}
    for current, dirs, files in os.walk(root, onerror=walk_error):
        here = Path(current)
        for name in sorted(dirs + files):
            path = here / name
            relative = path.relative_to(root).as_posix()
            info = path.lstat()
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077, 'migration_unsafe_entry')
            is_directory = stat.S_ISDIR(info.st_mode)
            if document_locks:
                if relative in DOCUMENT_LOCAL_STATE:
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'migration_unsafe_entry')
                    continue
                require(document_member(relative, is_directory), 'migration_unexpected_document_member')
            if is_directory:
                entries[relative] = None
                continue
            shared = (document_locks and shared_publication_file(relative) or
                      bundled_documents and relative.startswith('documents/') and
                      shared_publication_file(relative.removeprefix('documents/')))
            require(stat.S_ISREG(info.st_mode) and (info.st_nlink == 1 or shared), 'migration_unsafe_entry')
            if omit_manifest and relative == 'manifest.json':
                continue
            inode = info.st_dev, info.st_ino
            digest = digests.get(inode)
            if digest is None:
                with path.open('rb') as record:
                    digest = file_digest(record, 'sha256').hexdigest()
                if shared and info.st_nlink > 1:
                    digests[inode] = digest
            entries[relative] = [info.st_size, digest]
    return entries


def retired_member(store, relative):
    if store == 'indexes':
        match = INDEX.fullmatch(relative)
        return bool(match and (match[3] or match[2] == RETIRED_VECTOR))
    return bool(re.fullmatch(
        r'jobs/[a-f0-9]{32}/(?:descriptions\.json|description-plan-[a-f0-9]{64}\.json)', relative))


def active_entries(entries, store):
    prefix = store + '/'
    return {name[len(prefix):]: value for name, value in entries.items()
            if name.startswith(prefix) and not retired_member(store, name[len(prefix):])}


def copy_store(source, destination, entries, *, documents=False):
    destination.mkdir(mode=0o700)
    shared = {}
    for relative, description in sorted(entries.items()):
        target = destination / relative
        if description is None:
            target.mkdir(mode=0o700)
        else:
            key = (target.name, *description) if documents and shared_publication_file(relative) else None
            if key in shared:
                # Verify each source path, even when its destination bytes can be shared.
                with (source / relative).open('rb') as original:
                    require(os.fstat(original.fileno()).st_size == description[0] and
                            file_digest(original, 'sha256').hexdigest() == description[1],
                            'migration_store_copy_changed')
                os.link(shared[key], target)
                continue
            require(description[0] <= shutil.disk_usage(destination).free, 'migration_archive_space')
            with (source / relative).open('rb') as original, target.open('xb') as output:
                shutil.copyfileobj(original, output)
                output.flush()
                os.fsync(output.fileno())
            target.chmod(0o600)
            if key is not None:
                shared[key] = target
    require(inventory(destination, document_locks=documents) == entries, 'migration_store_copy_changed')


def snapshot_members(reader, directory, catalogue, sources):
    require(set(sources)==set(catalogue._source_paths), 'migration_invalid_sources')
    files = {'catalogue.json', 'source-map.json'}
    for revision, source in sources.items():
        require(source['original'] in {revision+'-original'+suffix for suffix in ('.pdf','.txt','.md')},
                'migration_invalid_original')
        reader._verify_original(directory, source)
        files.update((catalogue._source_paths[revision], source['original']))
    return files


def publications(documents, indexes, entries):
    private_dir(documents / 'jobs')
    reader = Queue(documents, documents / 'unused', request_only=True)
    try:
        members = {'jobs'}
        previews = {}
        drafts = {}

        def include(directory, files):
            prefix = directory.relative_to(documents).as_posix()
            members.add(prefix)
            members.update(f'{prefix}/{name}' for name in files)

        for job in sorted(reader.jobs.iterdir()):
            require(JOB.fullmatch(job.name) is not None and job.is_dir(), 'migration_invalid_document_job')
            info = reader.status(job.name)
            require(info['state'] in ('draft', 'failed'), 'migration_document_worker_pending')
            binding = intake.load_json(job/'meta.json')
            require(binding['metadata']['id']==job.name, 'migration_invalid_document_job')
            job_files = {'meta.json', 'status.json'}
            upload = 'upload'+info['kind']
            if (job/upload).exists():
                require(intake.hash_bytes(intake.read_file(job/upload, MAX_RETAINED_ORIGINAL))==binding['sha256'],
                        'migration_invalid_original')
                job_files.add(upload)
            elif info['state']=='failed':
                raise ValueError('migration_missing_failed_original')
            revision = documents/('R-'+job.name)
            if info['state']=='draft' or revision.exists():
                if info['state']=='draft':
                    _, source, _, _, _, review, _ = reader._draft(job.name)
                else:
                    review = intake.load_json(revision/'review.json')
                    _, _, source = intake.reviewed_document(documents, revision.name, review=review, draft_view=True)
                    require(review['document']==binding.get('document','D-'+job.name) and source['original']=='original'+info['kind']
                            and source['original_sha256']==binding['sha256'], 'migration_invalid_original')
                revision_files = {'source.json','source.md','review.json',source['original']}
                if info['processing']=='structured':
                    report = intake.load_json(revision/'chunker-report.json')
                    require(type(report) is dict, 'migration_invalid_chunker_report')
                    revision_files.update(('chunker-report.json','contract_chunks.jsonl'))
                include(revision, revision_files)
            if info['state']=='draft':
                drafts[revision.name] = source
                preview=reader._preview_record(job.name)
                if preview is not None:
                    job_files.add('preview.json')
                    require(preview['snapshot'] not in previews, 'migration_invalid_preview')
                    previews[preview['snapshot']] = revision.name, preview
            include(job, job_files)
        for directory in sorted(documents.glob('snapshot-preview-*')):
            digest = intake.hash_bytes(intake.read_file(directory/'catalogue.json', intake.MAX_METADATA))
            catalogue = Catalogue(directory, digest, allow_real=True)
            require(len(catalogue._source_paths)==1, 'migration_invalid_preview')
            revision, = catalogue._source_paths
            require(revision in drafts, 'migration_invalid_preview')
            source = drafts[revision]
            marker = directory/intake.PREVIEW_MARKER
            current = previews.pop(directory.name, None)
            files = set()
            if current is not None:
                require(current[0]==revision and len(catalogue.collections)==1, 'migration_invalid_preview')
                reader._load_preview(revision.removeprefix('R-'), current[1], next(iter(catalogue.collections)), source)
            if marker.exists():
                identity = {'revision':revision,'catalogue_sha256':digest}
                saved = intake.load_json(marker)
                require(saved=={'snapshot':directory.name, **identity} or
                        current is not None and saved==identity, 'migration_invalid_preview')
                files.add(marker.name)
            else:
                require(current is not None, 'migration_invalid_preview')
            sources = intake.load_json(directory/'source-map.json')
            require(sources=={revision:{**source,'original':revision+'-'+source['original']}},
                    'migration_invalid_preview')
            include(directory, files | snapshot_members(reader,directory,catalogue,sources))
        require(not previews, 'migration_missing_preview')
        history, pending = reader._read_publication_state()  # sealed copy or private incoming archive
        require(pending is None, 'migration_publication_pending')
        if history:
            members.add('published.json')
        require(len(set(history)) == len(history), 'migration_invalid_publication_history')
        for snapshot in history:
            directory, manifest, sources, digest = reader._published_snapshot(snapshot)
            catalogue = Catalogue(directory, digest, allow_real=True)
            files = snapshot_members(reader, directory, catalogue, sources)
            for document in manifest['documents']:
                intake.verify_corrected_source(directory,document,sources[document['revision']])
            if (directory/'scope-policy.json').exists():
                files.add('scope-policy.json')
            include(directory, files)
        require({name for name in entries if not retired_member('documents', name)} == members,
                'migration_unexpected_document_member')
        store = Store(indexes)
        models = {c.vector_identity: c for c in (EmbeddingConfig(model, '0'*64) for model in MODELS)}
        retained = {}
        for path in sorted(indexes.iterdir()):
            match = INDEX.fullmatch(path.name)
            require(match is not None, 'migration_unsupported_index')
            snapshot, identity, suffix = match.groups()
            require(identity in models or identity == RETIRED_VECTOR, 'migration_unsupported_index')
            if snapshot not in retained:
                require(snapshot in history, 'migration_publications_changed')
                retained[snapshot] = Publication._from_snapshot(reader, snapshot)[0]
            if not retired_member('indexes', path.name):
                store.read(retained[snapshot], models[identity])
        return history
    finally:
        reader.close()


def wp_rows(path):
    with path.open('rb') as source:
        while line := source.readline(16_000_001):
            require(len(line) <= 16_000_000 and line.endswith(b'\n'), 'migration_wordpress_record_size')
            owner, record = json.loads(line)
            require(owner in {'settings_profile','source_authority','report_retention','problem_reports','resolution_history','mock_usage'},
                    'migration_wordpress_owner')
            yield owner, record


def validate_report_sources(bundle):
    """Check the exact retained citation identity, independent of live disclosure."""
    reader = Queue(bundle/'documents', bundle/'unused', request_only=True)
    try:
        catalogues = {}
        history, pending = reader._read_publication_state()
        require(pending is None, 'migration_publication_pending')
        def retained(snapshot):
            # An imported report is a legacy WordPress record. Its payload
            # remains hash-checked even when its old publication was compacted.
            if snapshot not in history:
                return None
            if snapshot not in catalogues:
                directory, _, _, digest = reader._published_snapshot(snapshot)
                catalogues[snapshot] = Catalogue(directory, digest, allow_real=True)
            return catalogues[snapshot]

        for owner, record in wp_rows(bundle/'wordpress.jsonl'):
            if owner != 'problem_reports' or record['original'] is None:
                continue
            raw = base64.b64decode(record['original'], validate=True)
            require(sha256(raw).hexdigest() == record['original_sha'], 'migration_original_changed')
            original = json.loads(raw)
            snapshot = original.get('snapshot')
            trace = original.get('trace') or {}
            refs = dict(trace.get('source_refs', {}))
            citations = original.get('visible', {}).get('citations', [])
            catalogue = retained(snapshot)
            for citation in citations:
                key = citation['citation_id']
                refs.setdefault(key, None)
                require(citation.get('snapshot', snapshot) == snapshot, 'migration_report_snapshot_changed')
                if catalogue is None:
                    continue
                passage = catalogue.passages.get(key)
                require(passage is not None and citation.get('revision_id', passage.revision) == passage.revision,
                        'migration_report_citation_changed')
            for key, expected in refs.items():
                if catalogue is None:
                    continue
                passage = catalogue.passages.get(key)
                require(passage is not None and (expected is None or passage.excerpt_hash == expected),
                        'migration_report_citation_changed')
            if record['investigation'] is not None:
                investigation = json.loads(base64.b64decode(record['investigation'], validate=True))
                for reproduction in investigation.get('reproductions', []):
                    preview = reproduction.get('preview') or {}
                    if preview.get('snapshot') is not None:
                        retained(preview['snapshot'])
    finally:
        reader.close()


def seal_bundle(data, bundle, wordpress, *, fenced=False):
    private_dir(data)
    private_dir(bundle.parent)
    require(not bundle.is_relative_to(data) and not data.is_relative_to(bundle), 'migration_bundle_path')
    private_dir(wordpress.parent)
    require(wordpress.is_file() and not wordpress.is_symlink() and not wordpress.stat().st_mode & 0o077,
            'migration_wordpress_snapshot_required')
    bundle.mkdir(mode=0o700)
    with (nullcontext() if fenced else idle_data(data)), (nullcontext() if fenced else workspace_state_lock(data/'documents')):
        # Settled-result delivery may outlive the provider lock. Its private
        # temporary slots are never part of the assistant snapshot.
        require(not (data/'tmp/qualification-events.jsonl').exists(), 'migration_simulation_present')
        reader = Queue(data/'documents', data/'unused', request_only=True)
        try:
            reader._clean_publication_stages()
        finally:
            reader.close()
        for name in ('documents', 'indexes'):
            entries = inventory(data/name, document_locks=name=='documents')
            copy_store(data/name, bundle/name, {key:value for key,value in entries.items()
                                                 if not retired_member(name, key)}, documents=name=='documents')
        catalogue = data/'provider'/models.NAME
        if catalogue.exists() or catalogue.is_symlink():
            models.load(catalogue.parent)
            shutil.copyfile(catalogue, bundle/models.NAME)
            (bundle/models.NAME).chmod(0o600)
        live, prior = (json.loads(wordpress.with_suffix('.jsonl.ledger').read_text()) if fenced
                       else (None, None))
        export_ledger(data, bundle/'ledger.sqlite', fenced=True, expected_source=live)
        export_history(data, bundle, prior)
    shutil.copyfile(wordpress, bundle/'wordpress.jsonl')
    (bundle/'wordpress.jsonl').chmod(0o600)
    files = inventory(bundle, bundled_documents=True)
    document_entries = {name.split('/',1)[1]: value for name,value in files.items() if name.startswith('documents/')}
    history = publications(bundle/'documents', bundle/'indexes', document_entries)
    validate_report_sources(bundle)
    manifest = {'schema': 4, 'history': history, 'ledger': ledger_totals(bundle),
                'descriptions': {'verified': 0, 'historical': 0}, 'files': files}
    with (bundle/'manifest.json').open('xb') as output:
        os.fchmod(output.fileno(), 0o600)
        raw = json.dumps(manifest, sort_keys=True, separators=(',',':')).encode() + b'\n'
        require(len(raw) <= 16_000_000, 'migration_archive_directory_limit')
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    sync_directory(bundle)
    return manifest


def read_manifest(bundle, expected=None):
    require((bundle/'manifest.json').is_file(), 'migration_manifest_required')
    raw = intake.read_file(bundle/'manifest.json', 16_000_000)
    require(expected is None or sha256(raw).hexdigest()==expected, 'migration_manifest_changed')
    try:
        manifest = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError('migration_manifest_invalid') from None
    require(type(manifest) is dict and type(manifest.get('schema')) is int and manifest['schema'] in (3, 4)
            and set(manifest)=={'schema','history','ledger','descriptions','files'},
            'migration_format_unsupported')
    return manifest


def verify_bundle(bundle, expected=None):
    private_dir(bundle)
    manifest = read_manifest(bundle, expected)
    entries = inventory(bundle, omit_manifest=True, bundled_documents=True)
    required = {'documents','indexes','ledger.sqlite','wordpress.jsonl'}
    allowed = required if manifest['schema']==3 else required | {'history', models.NAME}
    require(manifest['files']==entries and required <= {p.split('/')[0] for p in entries} <= allowed,
            'migration_bundle_inventory_changed')
    if models.NAME in entries:
        models.load(bundle)
    document_entries = inventory(bundle/'documents', document_locks=True)
    require(document_entries ==
            {name.removeprefix('documents/'): value for name, value in entries.items() if name.startswith('documents/')},
            'migration_unexpected_document_member')
    require(publications(bundle/'documents',bundle/'indexes',document_entries)==manifest['history'],
            'migration_publications_changed')
    counts = manifest['descriptions']
    require(type(counts) is dict and set(counts) == {'verified', 'historical'}
            and all(type(value) is int and value >= 0 for value in counts.values())
            and (not any(counts.values()) or any(retired_member('documents', name) for name in document_entries)),
            'migration_description_history_invalid')
    validate_report_sources(bundle)
    require(ledger_totals(bundle)==manifest['ledger'], 'migration_ledger_inventory_changed')
    return manifest


def bundle_review(manifest):
    return {'publications': len(manifest['history']), 'ledger': manifest['ledger'],
            'historical_ledger': manifest['files']['ledger.sqlite'][1],
            'wordpress': manifest['files']['wordpress.jsonl'][1],
            'retired_description_files': sum(name.startswith('documents/') and
                retired_member('documents', name.removeprefix('documents/')) for name in manifest['files']),
            'retired_indexes': sum(name.startswith('indexes/') for name in manifest['files']) -
                len(active_entries(manifest['files'], 'indexes')),
            'indexes': len(active_entries(manifest['files'], 'indexes'))}


def install_files(data, bundle, expected, *, baseline, plan, stage_only=False, activate=False, reviewed=False):
    """Replace only a provably empty workspace. An exact retry is harmless."""
    private_dir(data.parent)
    require(GENERATION.fullmatch(baseline) is not None and re.fullmatch(
        re.escape(expected) + r':[a-f0-9]{64}', plan) is not None, 'migration_approval')
    # The reviewed manifest binds every staged byte. Compare the copies with
    # it without parsing every document again during staging and activation.
    manifest = read_manifest(bundle, expected) if activate or reviewed else verify_bundle(bundle, expected)
    history_files = {k:v for k,v in manifest['files'].items()
                     if k in ('ledger.sqlite', 'history') or k.startswith('history/')}
    history_files['manifest.json'] = [(bundle/'manifest.json').stat().st_size, expected]
    parked = data.parent / ('migration-empty-' + expected)
    prepared = data.parent / ('migration-stage-' + expected)
    retained = data.parent / ('migration-history-' + expected)
    plan_record = plan+'\n'+baseline

    def matches_installed():
        for name in ('documents','indexes'):
            wanted = active_entries(manifest['files'], name)
            if inventory(data/name, document_locks=name=='documents') != wanted:
                return False
        return (provider_matches(data) and (data/'manifest.sha256').read_text()==expected
                and (data/'migration-plan').read_text()==plan_record)

    def provider_matches(directory):
        provider = inventory(directory/'provider')
        expected_names = {'live.sqlite', 'owner.lock'}
        if models.NAME in manifest['files']:
            expected_names.add(models.NAME)
            if provider.get(models.NAME) != manifest['files'][models.NAME]:
                return False
        if set(provider) != expected_names:
            return False
        # History stays inside cancellable staging until the predecessor is parked.
        history = directory/'history' if directory == prepared and (directory/'history').is_dir() else retained
        if not history.is_dir() or inventory(history)!=history_files:
            return False
        predecessor = parked if parked.exists() else data
        require_omitted_ledger(EmbeddingLedger(directory/'provider/live.sqlite'),
                               EmbeddingLedger(predecessor/'provider/live.sqlite'), expected=baseline)
        return True

    def publish_prepared():
        history = prepared/'history'
        if history.is_dir():
            require(not retained.exists(), 'migration_destination_competing_history')
            history.rename(retained)
            sync_directory(data.parent)
        prepared.rename(data)
        sync_directory(data.parent)

    if parked.exists():
        private_dir(parked)
    if parked.exists() and data.exists():
        with idle_data(data), workspace_state_lock(data/'documents'):
            require(matches_installed(), 'migration_destination_competing_history')
            return
    if prepared.exists() and not activate and not parked.exists() and data.exists():
        if (prepared/'migration-plan').read_text()!=plan_record:
            with idle_data(data), workspace_state_lock(data/'documents'):
                require_empty_ledger(EmbeddingLedger(data/'provider/live.sqlite'), expected=baseline)
                shutil.rmtree(private_dir(prepared))
    if not prepared.exists():
        require(not activate,'migration_staging_missing')
        with idle_data(data), workspace_state_lock(data/'documents'):
            require_empty_ledger(EmbeddingLedger(data/'provider/live.sqlite'), expected=baseline)
            require_empty_workspace(data)
            with tempfile.TemporaryDirectory(prefix='.migration-', dir=data.parent) as temp:
                candidate = Path(temp) / 'data'
                candidate.mkdir(mode=0o700)
                for name in ('documents','indexes'):
                    expected_store = active_entries(manifest['files'], name)
                    copy_store(bundle/name, candidate/name, expected_store, documents=name=='documents')
                (candidate/'tmp').mkdir(mode=0o700)
                provider = candidate/'provider'
                provider.mkdir(mode=0o700)
                (provider/'owner.lock').touch(mode=0o600)
                if models.NAME in manifest['files']:
                    shutil.copyfile(bundle/models.NAME, provider/models.NAME)
                    (provider/models.NAME).chmod(0o600)
                target_ledger = provider/'live.sqlite'
                require(not retained.exists(), 'migration_destination_competing_history')
                copy_store(bundle, candidate/'history', history_files)
                fd = os.open(target_ledger, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd,'wb') as output, (data/'provider/live.sqlite').open('rb') as original:
                    shutil.copyfileobj(original, output)
                    output.flush()
                    os.fsync(output.fileno())
                ledger=EmbeddingLedger(target_ledger)
                with ledger._transaction() as db:
                    ledger._latch(db, MIGRATION_RECONCILIATION)
                intake.write_file(candidate/'manifest.sha256', expected.encode())
                intake.write_file(candidate/'migration-plan', plan_record.encode())
                candidate.rename(prepared)
                sync_directory(prepared.parent)
    private_dir(prepared)
    require((prepared/'manifest.sha256').read_text()==expected
            and (prepared/'migration-plan').read_text()==plan_record
            and all(inventory(prepared/name, document_locks=name=='documents') ==
                    active_entries(manifest['files'], name)
                    for name in ('documents','indexes'))
            and provider_matches(prepared)
            and not any(private_dir(prepared/'tmp').iterdir()),
            'migration_staging_changed')
    if stage_only:
        return
    if data.exists():
        with idle_data(data), workspace_state_lock(data/'documents'):
            predecessor = EmbeddingLedger(data/'provider/live.sqlite')
            with predecessor._transaction() as db:
                require_empty_state(predecessor, db)
                baseline_digest(predecessor, baseline)
                require(not parked.exists(), 'migration_destination_competing_history')
                require_empty_workspace(data)
                require(provider_matches(prepared), 'migration_staging_changed')
                data.rename(parked)
                sync_directory(data.parent)
                publish_prepared()
    else:
        require(parked.is_dir(), 'migration_destination_missing')
        publish_prepared()
    require(matches_installed(), 'migration_staging_changed')


def main():
    os.umask(0o077)
    action, raw_data, *arguments = sys.argv[1:]
    data = Path(raw_data)
    lock_path = private_dir(data.parent)/'.setup.lock'
    require(os.path.samestat(lock_path.stat(),os.fstat(3)), 'migration_release_lock')
    if action == 'verify-archive':
        bundle, expected = arguments
        verify_bundle(Path(bundle), expected)
        return {'verified': True}
    require(action == 'activate', 'invalid_migration_action')
    bundle, expected, baseline, plan = arguments
    install_files(data, Path(bundle), expected, activate=True, baseline=baseline, plan=plan)
    return {'installed': expected}


if __name__ == '__main__':
    try:
        print(json.dumps(main()))
    except (ValueError, OSError, RuntimeError) as error:
        message = str(error)
        print(json.dumps({'error': message if re.fullmatch(r'[a-z_]+', message) else 'migration_component_failed'}))
        raise SystemExit(1)
