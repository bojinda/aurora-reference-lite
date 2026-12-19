"""Publication-bound embedding builds on the existing managed document worker."""
from dataclasses import replace
from pathlib import Path
import secrets
from document_intake import load_json
from document_jobs import save_status
from embedding_index import Build, EXCERPT, Publication, Store
from openai_adapter import AdapterError, require
from openai_embeddings import MODELS, PROJECT_ID, EmbeddingConfig, digest
from embedding_execution import EmbeddingOwner, Permission, index_binding, index_plan
from embedding_ledger import INDEX_LIMIT, EmbeddingLedger
from provider_management import credential_revision
from quota_admin import Subject
from usage_ledger import LedgerUnavailable, Refused, Units

# Keep the existing private document-worker status file across matched updates.
STATUS = '.minilm-index.json'


def status(queue):
    try:
        return load_json(queue.root / STATUS)
    except FileNotFoundError:
        return {}


def pending(queue):
    current = status(queue)
    return current.get('model') in MODELS and current.get('state') in ('queued', 'building')


def inventory(publication, store):
    result = {}
    configs = (EmbeddingConfig(model, '0' * 64) for model in MODELS)
    for config in configs:
        try:
            store.read(publication, config)
        except FileNotFoundError:
            result[config.model] = 'missing'
        except (OSError, ValueError):
            result[config.model] = 'unreadable'
        else:
            result[config.model] = 'ready'
    return result


def accounting_readiness(ledger, db, row, month):
    if row['fault']:
        return 'accounting_fault'
    if ledger._budget(db, month)['active_requests']:
        return 'accounting_outstanding'
    return None


def earlier_index(reader, store, model, active):
    config = EmbeddingConfig(model, '0' * 64)
    history = reader._publications()
    require(history[-1:] == [active], 'document_index_plan_changed')
    for snapshot in reversed(history[:-1]):
        path = store.path(snapshot, config)
        if not (path.exists() or path.is_symlink()):
            continue
        try:
            earlier, _ = Publication.retained(reader, snapshot)
            store.read(earlier, config)
        except (OSError, ValueError):
            return 'unreadable', None
        return 'ready', snapshot
    return 'missing', None


def cloud_plan(reader, store, model, project, ledger, publication):

    revision = credential_revision(ledger.path.parent)
    valid_project = isinstance(project, str) and PROJECT_ID.fullmatch(project)
    config = EmbeddingConfig(model, revision if revision not in (None, 'missing') else '0' * 64,
                             project=project if valid_project else None)
    asset = Path(__file__).resolve().parents[1] / 'cl100k_base.tiktoken'
    earlier, previous = earlier_index(reader, store, model, publication.snapshot)
    work = Build(reader, store, config, asset, previous=previous)
    require(work.publication == publication, 'document_index_plan_changed')
    operations = [request for _, request in work.work]
    tokens = sum(request.tokens for request in operations)
    cost = sum(config.rates.cost(Units(request.tokens, 0, 0)) for request in operations)
    problem = None
    cap = None
    with ledger._transaction(read_only=True) as db:
        row, limits, _, _, month = ledger._state(db, read_only=True)
        if not operations:
            problem = accounting_readiness(ledger, db, row, month)
        if operations:
            try:
                require(len(operations) <= INDEX_LIMIT, 'embedding_index_token_limit')
                require(valid_project, 'project_required')
                require(revision not in (None, 'missing'), 'credential_unavailable')
                from managed_provider import require_embedding_model
                require_embedding_model(ledger.path.parent, project, model)
                ledger._quiet(db, row)
                ledger._authorize_spending(db, month, limits, project=config.project)
                budget = ledger._budget(db, month)
                ledger._global_check(row, replace(limits, standard=config.rates), budget,
                                     'standard', cost, tokens, ignore_pause=True)
                cap = sum(budget['index_'+key] for key in ('settled_cost', 'reserved_cost', 'uncertain_cost')) + cost
            except (AdapterError, Refused) as error:
                problem = error.reason
    review = digest(dict(plan=index_plan(work), revision=row['revision'], month=month, cost=cost, tokens=tokens))
    return work, dict(review=review, input_tokens=tokens, cost=cost, reason=problem, cap=cap,
                      earlier_index=earlier, inputs=sum(len(request.inputs) for request in operations),
                      reused=sum(key in work.cache for _, key in work.rows),
                      reviewed_period=(row['revision'], month))


def request(queue, method, meta, *, progress=False):
    if progress:
        require(method == 'GET' and meta is None, 'invalid_embedding_index_request')
        previous = status(queue)
        if previous and queue._publications()[-1:] != [previous.get('publication')]:
            return {'state': 'failed', 'reason': 'document_index_plan_changed'}
        return previous
    summary = {}
    try:
        require(type(meta) is dict and type(meta.get('model')) is str and meta.get('model') in MODELS,
                'embedding_model_unavailable')
        model = meta['model']
        data = queue.root.parent
        store = Store(data / 'indexes')
        publication, _ = Publication.current(queue)
        indexes = inventory(publication, store)
        summary = dict(publication=publication.snapshot, model=model, representation=EXCERPT,
                       collections=list(publication.collections), passages=len(publication.rows), indexes=indexes,
                       vector_identity=EmbeddingConfig(model, '0' * 64).vector_identity)
        active = status(queue)
        if pending(queue):
            return dict(summary, state=active['state'], building_model=active['model'])
        ledger = EmbeddingLedger(data / 'provider/live.sqlite')
        if indexes[model] != 'missing':
            with ledger._transaction(read_only=True) as db:
                row, _, _, _, month = ledger._state(db, read_only=True)
                reason = accounting_readiness(ledger, db, row, month)
            if indexes[model] == 'unreadable':
                return dict(summary, state='unavailable', reason='invalid_embedding_index', accounting_reason=reason)
            return dict(summary, state='ready', cost=0, input_tokens=0, accounting_reason=reason)
        _, estimate = cloud_plan(queue, store, model, meta.get('project'), ledger, publication)
        summary.update({key: estimate[key] for key in (
            'review', 'cost', 'input_tokens', 'reason', 'earlier_index', 'inputs', 'reused')})
        if method == 'POST':
            require(meta.get('review') == summary['review'], 'document_index_plan_changed')
            require(not summary.get('reason'), summary.get('reason'))
            actor = meta['actor']
            require(type(actor) is int and actor > 0, 'embedding_not_permitted')
            require(meta.get('confirm_paid') is True and type(meta.get('collections')) is list
                    and set(publication.collections) <= set(meta['collections']), 'embedding_index_scope_denied')
            with queue._locked():
                require(queue._publications()[-1:] == [publication.snapshot], 'document_index_plan_changed')
                if pending(queue):
                    return status(queue)
                state = dict(summary, state='queued', actor=actor, project=meta.get('project'))
                save_status(queue.root, state, filename=STATUS)
                return state
        require(method == 'GET', 'invalid_embedding_index_request')
        if active.get('state') == 'failed' and active.get('publication') == publication.snapshot and active.get('model') == model:
            summary['last_failure'] = active.get('reason')
        return dict(summary, state='blocked' if summary.get('reason') else 'available')
    except (AdapterError, Refused) as error:
        return dict(summary, state='unavailable', reason=error.reason)
    except (LedgerUnavailable, OSError, ValueError):
        return dict(summary, state='unavailable', reason='embedding_index_storage_unavailable')


def build_cloud(queue, store, data, state):
    with EmbeddingOwner(data / 'provider', managed=True) as owner:
        # The reviewed document build can reserve and settle while Ask is paused.
        owner._ledger.allow_paused_maintenance = True
        publication, _ = Publication.current(queue)
        work, estimate = cloud_plan(queue, store, state['model'], state['project'], owner._ledger, publication)
        require(work.publication.snapshot == state['publication'] and state['review'] == estimate['review'],
                'document_index_plan_changed')
        require(not estimate['reason'], estimate['reason'])
        rid = secrets.token_hex(16)
        permission = Permission(Subject(state['actor'], ('administrator',), ('standard',)),
                                state['review'], index_binding(rid, work, estimate['cap'] or 0),
                                work.publication.collections)
        outcome = owner.build_index(rid, permission, work, lambda *_: permission,
                                    index_month_cap=estimate['cap'] or 0, reviewed_period=estimate['reviewed_period'])
        if outcome.status == 'unconfirmed':
            raise Refused('index_charge_unconfirmed')
        if outcome.index_identity is None:
            raise Refused(outcome.reason)


def run(queue):
    with queue._locked():
        state = status(queue)
        if not pending(queue):
            return False
        if state.get('state') == 'building':
            save_status(queue.root, dict(state, state='failed', reason='embedding_index_interrupted'), filename=STATUS)
            return True
        if state.get('state') != 'queued':
            return False
        state['state'] = 'building'
        save_status(queue.root, state, filename=STATUS)
    try:
        data = queue.root.parent
        store = Store(data / 'indexes')
        build_cloud(queue, store, data, state)
        state['state'] = 'ready'
    except (AdapterError, Refused) as error:
        state.update(state='failed', reason=error.reason)
    except BlockingIOError:
        state.update(state='failed', reason='accounting_busy')
    except LedgerUnavailable:
        state.update(state='failed', reason='accounting_unavailable')
    except (OSError, ValueError):
        state.update(state='failed', reason='embedding_index_storage_unavailable')
    save_status(queue.root, state, filename=STATUS)
    return True
