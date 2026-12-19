"""Short-lived management of the established SiteGround accounting state."""

import fcntl
import os
import tempfile
import time

import model_catalogue as models
from provider_connections import CONNECTIONS, DEFAULT
import openai_adapter as adapter
import profile_https as wire
import semantic_diagnostics as semantic
from embedding_execution import QUERY_LIMIT, selector_passes
from document_intake import read_file, sync_directory, workspace_state_lock
from embedding_index import Store
from embedding_ledger import EmbeddingLedger, Stage
from live_execution import LOCK_NAME, STATE_NAME, check_private, provider_owner_fd
from profile_authority import _subject
from profile_indexed import PublishedReader, QUALIFIED_ANSWER_RECORD, curated_modes, indexed_activation
from profile_research import research_plan
from provider_management import (clean_credential_stages, credential_edit_revision, credential_revision,
                                 credential_stages, exact, save_credential_file)
from quota_admin import Administrator
from site_migration import MIGRATION_RECONCILIATION, archived_query_policy, lifetime_settlements, reconciliation_review, reconcile_migration
from usage_ledger import LedgerUnavailable, Limits, Refused, Units

READ_ACTIONS = frozenset(('status', 'state', 'query-status', 'research-status', 'migration-history'))
ACTIONS = READ_ACTIONS | frozenset(('pause', 'guard', 'credential-cleanup', 'credential', 'model',
                                   'funding', 'query-policy', 'enable', 'recover', 'configure',
                                   'reconcile-migration', 'verify_connection', 'guest-cleanup'))


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def catalogue(directory):
    path = directory / models.NAME
    return models.load(directory) if path.exists() or path.is_symlink() else models.initial()


def available_models():
    return [record for record, stages in models.qualified_models() if 'answer' in stages]


def verification_path(directory, connection):
    return directory / ('.connection-' + connection.id + '.json')


def connection_settings(connection, project):
    return dict(host=connection.host, contract=connection.contract, path=connection.verify_path,
                project=(project or None) if connection == DEFAULT else None)


def connection_status(directory, connection, project):
    revision = credential_edit_revision(directory, connection)
    result = dict(label=connection.label, revision=revision, status='unavailable', checked_at=None,
                  can_verify=False)
    if revision == 'missing':
        result['status'] = 'not_configured'
    elif revision and adapter.HEX.fullmatch(revision):
        if connection.verify_path is None:
            result['status'] = 'unsupported'
            return result
        result.update(status='unverified', can_verify=True)
        try:
            cap = 2048
            raw = read_file(verification_path(directory, connection), cap)
            record = adapter.decode(raw, cap)
            if (record['revision'] == revision and record['settings'] == connection_settings(connection, project)
                    and type(record['checked_at']) is int and type(record['verified']) is bool):
                result.update(status='verified' if record['verified'] else 'verification_failed',
                              checked_at=record['checked_at'])
                missing = record.get('missing_models')
                if record['verified'] and type(missing) is list and all(type(model) is str for model in missing):
                    result['missing_models'] = missing
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return result


def verify_connection(directory, connection, revision, project, owner_fd):
    settings = connection_settings(connection, project)
    require(connection.verify_path is not None and credential_revision(directory, connection) == revision,
            'credential_changed')
    credential = wire.read_bound_credential(directory, revision, project=settings['project'], connection=connection)
    token = provider_owner_fd.set(owner_fd)
    try:
        try:
            listed = wire.verify_connection(connection, credential)
        except (wire.TransportUnavailable, ValueError, TypeError, KeyError):
            listed = None
    finally:
        provider_owner_fd.reset(token)
    record = dict(revision=revision, settings=settings, verified=listed is not None, checked_at=int(time.time()))
    if listed is not None:
        frozen = curated_modes()
        required = {frozen['indexed']['model'],
                    next(model['model'] for model in available_models() if model['id'] == QUALIFIED_ANSWER_RECORD)}
        for arm in frozen['arms'].values():
            required.update(options['model'] for options in selector_passes(frozen['common'] | arm).values())
        record['missing_models'] = sorted(required - listed)
    write_verification(directory, connection, record)
    return {'saved': True}


def require_embedding_model(directory, project, model):
    missing = connection_status(directory, DEFAULT, project).get('missing_models', [])
    require(model not in missing, 'openai_embedding_model_unavailable')


def write_verification(directory, connection, record):
    with tempfile.NamedTemporaryFile(dir=directory, prefix='.connection-check-', delete=False) as handle:
        temporary = handle.name
        try:
            handle.write(adapter.canonical(record))
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, verification_path(directory, connection))
            sync_directory(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def operator_status(state, directory, project=None):
    return {
        'models': [{k: record[k] for k in ('id', 'name', 'model', 'efforts')}
                   for record in available_models() if record['id'] not in state.get('archived', [])],
        'assignment': state['assignments']['standard'],
        'qualified_answer_archived': QUALIFIED_ANSWER_RECORD in state.get('archived', []),
        'catalogue_revision': state['revision'],
        'catalogue_saved': (directory / models.NAME).exists(),
        'credential_revision': credential_edit_revision(directory),
        'connections': {c.id:connection_status(directory, c, project) for c in CONNECTIONS.values()},
        'credential_cleanup': bool(credential_stages(directory)),
    }


def management_state(ledger, directory):
    from profile_live import FRESH_INVENTORY
    from quota_admin import EMPTY

    archived_policy = archived_query_policy(directory.parent.parent)
    with ledger._transaction(read_only=True) as db:
        row, limits, _, day, month = ledger._state(db, read_only=True)
        ledger._verify_binding_inventory(db)
        budget = ledger._budget(db, month)
        limits, spending_problem = ledger.spending_period(db, month, limits)
        policy_revision, policy = ledger._policy(db)
        initial_policy = (policy_revision == 1 and policy == EMPTY and archived_policy is None and
                          db.execute('SELECT 1 FROM live_profile_migration WHERE legacy_inventory_sha256=?',
                                     (FRESH_INVENTORY,)).fetchone() is not None)
        daily_used = ledger.daily_queries(db, day)
        lifetime = lifetime_settlements(db)
        funding = ledger.funding_display(db)
        spending = ledger.provider_spending(db, month, funding, max(0, limits.dollars_micro - budget['used_cost']))
    draft = catalogue(directory)
    assignment = draft['assignments']['standard']
    standard = next((item['model'] for item in draft['models']
                     if assignment and item['id'] == assignment['id']), None)
    revision = credential_edit_revision(directory)
    credential = ('not_configured' if revision == 'missing' else
                  'staged_not_verified' if revision and not revision.startswith('empty-') else 'unavailable')
    return {'service': 'managed-backend', 'transport': 'controls-only',
            'credential': credential, 'configuration_revision': row['revision'],
            'policy_revision': policy_revision, 'policy': policy, 'lifetime': lifetime,
            'archived_query_policy': archived_policy, 'initial_query_policy': initial_policy,
            'daily_queries': daily_used,
            'migration_query_pending': row['fault'] == MIGRATION_RECONCILIATION and archived_policy is not None,
            'spending_problem': spending_problem,
            'funding': {**funding, 'spending': spending},
            'funding_options': {connection.id: connection.label for connection in CONNECTIONS.values()},
            'limits': {'dollars_micro': limits.dollars_micro, 'tokens': limits.tokens,
                       'standard_staged': limits.standard is not None},
            'summary': {**budget, 'day': day, 'month': month, 'timezone': row['timezone'],
                        'paused': bool(row['paused']), 'fault': bool(row['fault']),
                        'available_cost': max(0, limits.dollars_micro - budget['used_cost']),
                        'available_tokens': (None if limits.tokens is None
                                             else max(0, limits.tokens - budget['used_tokens']))},
            'profile': {'standard': standard, 'advanced': None}}


def activation(directory, data, request):
    revision = credential_revision(directory)
    require(revision not in ('missing', None), 'credential_unavailable')
    reader = PublishedReader(data / 'documents')
    state = catalogue(directory)
    connection = models.answer_connection(state)
    answer_revision = credential_revision(directory, connection)
    require(answer_revision not in ('missing', None), 'answer_credential_unavailable')
    plan = research_plan(adapter.canonical(request['policy']), state, answer_revision)
    require('research_mode' in request['indexed'], 'invalid_indexed_settings')
    publication, active = indexed_activation(reader, Store(data / 'indexes'), request.get('project'),
                                             revision, plan, request['indexed'], provider_directory=directory)
    missing = connection_status(directory, connection, request.get('project')).get('missing_models', [])
    require(plan.profile.model not in missing, 'openai_answer_model_unavailable')
    require(not any(options['model'] in missing for options in selector_passes(active.selection).values()),
            'openai_evidence_model_unavailable')
    allowed = request['collections']
    require(type(allowed) is list and any(cid in allowed for cid in publication.collections),
            'publication_access_required')
    return active


def reservation(active):
    profile = active.plan.profile
    stages = [Stage(profile.rates, Units(profile.max_input_tokens, profile.max_output_tokens), None, 'answer')]
    for task, options in selector_passes(active.selection).items():
        profile = semantic.profile(task, options)
        stages.append(Stage(profile.rates, Units(profile.max_input_tokens, profile.max_output_tokens), None, task))
    stages.append(Stage(active.config.rates, Units(QUERY_LIMIT, 0), None))
    providers = EmbeddingLedger.provider_reservation(stages)
    return providers, sum(providers.values()), sum(stage.limits.tokens for stage in stages)


def eligible(ledger, db, row, limits, day, month, active, subject, quote):
    require(limits.advanced is None and limits.advanced_reserve_micro == 0, 'ordinary_profile_unavailable')
    ledger._question_check(db, subject, day, month, 1)
    staged = Limits(limits.dollars_micro, limits.tokens, 0, active.plan.profile.rates, None)
    providers, cost, tokens = quote
    ledger._authorize_spending(db, month, limits, project=active.allocation_scope)
    ledger._check_provider_budget(db, month, providers)
    ledger._global_check(row, staged, ledger._budget(db, month), 'standard',
                         cost, tokens, ignore_pause=True)


def activation_subject(request, admin):
    subject = _subject(request['subject'], 'standard')
    require(subject.account == admin.account and 'administrator' in subject.roles,
            'management_forbidden')
    return subject


def status(ledger, directory, data, request, account):
    try:
        config = operator_status(catalogue(directory), directory, request.get('project'))
    except (Refused, LedgerUnavailable, ValueError, OSError):
        config = {}
    active = None
    subject = None
    problem = 'wordpress_prerequisites'
    if 'policy' in request:
        try:
            subject = _subject(request['subject'], 'standard')
            require(subject.account == account, 'management_forbidden')
            active = activation(directory, data, request)
            problem = None
        except (Refused, adapter.AdapterError) as err:
            problem = err.reason
        except Exception:
            problem = 'publication_index_or_profile_unavailable'
    configuration_problem = problem
    quote = reservation(active) if active is not None else None
    with ledger._transaction(read_only=True) as db:
        row, limits, _, day, month = ledger._state(db, read_only=True)
        ledger._verify_binding_inventory(db)
        budget = ledger._budget(db, month)
        quota_revision, _ = ledger._policy(db)
        selected = db.execute('SELECT identity FROM embedding_activation WHERE singleton=1').fetchone()
        interrupted = ledger.interrupted(db)
        allocation_valid = False
        funding_problem = None
        if active is not None:
            if row['fault']:
                problem = 'accounting_fault'
            else:
                try:
                    ledger._authorize_spending(db, month, limits, project=active.allocation_scope)
                    allocation_valid = True
                    eligible(ledger, db, row, limits, day, month, active, subject, quote)
                except (Refused, ValueError) as err:
                    problem = err.reason if isinstance(err, Refused) else str(err)
                    if not allocation_valid:
                        funding_problem = problem
        ready = active is not None and problem is None and bool(row['paused']) and not (
            row['fault'] or budget['active_requests'])
        enabled = (not row['paused'] and problem is None and allocation_valid and active is not None and selected is not None
                   and selected[0] == active.authorization_identity)
        return dict(config, ready=ready, enabled=enabled, paused=bool(row['paused']),
                    configuration_ready=active is not None, configuration_problem=configuration_problem,
                    reservation=None if quote is None else dict(
                        provider_costs=quote[0], cost=quote[1], tokens=quote[2],
                        available_cost=max(0, limits.dollars_micro - budget['used_cost']),
                        available_tokens=(None if limits.tokens is None
                                          else max(0, limits.tokens - budget['used_tokens']))),
                    execution_problem=problem if active is not None else None,
                    spending_authorized=allocation_valid, funding_problem=funding_problem,
                    required_funding=([CONNECTIONS[key].label for key in sorted(active.allocation_scope.connections)]
                                      if active is not None else []),
                    api_ready=any(info['status'] == 'verified' for info in config.get('connections', {}).values()),
                    fault=bool(row['fault']), outstanding=budget['active_requests'], interrupted=interrupted,
                    problem=problem, identity=active.authorization_identity if ready else None,
                    matched_identity=(active.identity if active is not None and selected is not None
                                      and selected[0] == active.authorization_identity else None),
                    revision=row['revision'], dollars_micro=limits.dollars_micro, tokens=limits.tokens,
                    quota_revision=quota_revision)


def held_owner(directory, fd):
    handle = os.fstat(fd)
    target = (directory / LOCK_NAME).lstat()
    check_private(handle)
    check_private(target)
    require(os.path.samestat(handle, target), 'accounting_unavailable')
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def control(data, request, *, owner_fd=3, update_pause=False):
    action = request['action']
    require(action in ACTIONS, 'invalid_operation')
    directory = data / 'provider'
    path = directory / STATE_NAME
    check_private(path.lstat())
    check_private((directory / LOCK_NAME).lstat())
    ledger = EmbeddingLedger(path)
    if action == 'research-status':
        require('policy' in request, 'invalid_operation')
        result = status(ledger, directory, data, request, request['actor'])
        return {key: result[key] for key in ('enabled', 'paused', 'fault', 'funding_problem',
                                             'configuration_problem', 'problem', 'matched_identity')}
    if action == 'query-status':
        with ledger._transaction(read_only=True) as db:
            _, _, _, day, _ = ledger._state(db, read_only=True)
            _, policy = ledger._policy(db)
            return {'used':ledger.daily_queries(db,day),'day':day,'limit':policy.get('daily_query_limit'),
                    'review_required':'daily_query_limit' not in policy}
    if action == 'guest-cleanup':
        from guest_admission import admission
        return {'pending': admission(data, owner_fd)}
    admin = Administrator(request['actor'], True)
    admin.require()
    if action == 'status':
        return status(ledger, directory, data, request, admin.account)
    if action == 'state':
        return management_state(ledger, directory)
    if action == 'migration-history':
        with ledger._transaction(read_only=True) as db:
            return reconciliation_review(data, ledger, db, request)
    if action == 'pause':
        # A deliberate Pause invalidates an Enable form even if already paused.
        # This transaction needs neither the execution lock nor provider assets.
        def check_pause_target():
            # A request launched against the predecessor must not advance the
            # pending ledger after a filesystem handoff.
            marker = data/'manifest.sha256'
            current = marker.read_text().strip() if marker.is_file() else ''
            require(current==request.get('migration_manifest',''), 'migration_pending')

        ledger.pause_managed(check=check_pause_target, only_if_enabled=update_pause)
        return {'saved': True}
    held_owner(directory, owner_fd)
    if action == 'query-policy':
        return ledger.save_daily_query_limit(admin, request['operation'], request['revision'],
                                             request['limit'], reviewed=request['reviewed'],
                                             archived=archived_query_policy(data.parent))
    if action == 'reconcile-migration':
        return reconcile_migration(data, ledger, request)
    if action == 'credential-cleanup':
        with ledger._transaction(read_only=True):
            clean_credential_stages(directory)
        return {'saved': True}
    if action == 'verify_connection':
        connection = CONNECTIONS.get(request['connection'])
        require(connection is not None, 'invalid_provider_key')
        return verify_connection(directory, connection, request['credential_revision'], request.get('project'), owner_fd)
    if action == 'recover':
        from hosted_research import cleanup_abandoned

        recovered = ledger.recover_interrupted()
        cleanup_abandoned(data, owner_fd)
        return {'saved': recovered is not None}
    if action == 'enable':
        subject = activation_subject(request, admin)
        with workspace_state_lock(data / 'documents'):
            active = activation(directory, data, request)
            require(active.authorization_identity == request['identity'], 'profile_changed')

            def check(db, row, limits, day, month):
                require(row['revision'] == request['revision'] and
                        ledger._policy(db)[0] == request.get('quota_revision'), 'stale_control')
                ledger._quiet(db, row)
                eligible(ledger, db, row, limits, day, month, active, subject, reservation(active))

            ledger.enable_indexed(admin, active, check=check)
        return {'saved': True}

    with ledger._transaction() as db:
        row, limits, utc, _, month = ledger._state(db)
        ledger._quiet(db, row)
        require(row['revision'] == request['revision'], 'stale_control')
        if action == 'guard':
            funding = ledger.provider_funding(db)
            if funding is None:
                ledger.check_migration_project(db, request.get('project'))
            elif DEFAULT.id in funding['connections']:
                require(funding['openai_project'] == request['project'], 'funding_openai_project_changed')
            return {'saved': True}
        if action == 'funding':
            return ledger.save_provider_funding(db, row, actor=admin.account, utc=utc,
                                                connections=request['connections'], project=request.get('project'),
                                                ceilings=request.get('ceilings'))
        if action == 'credential':
            connection = CONNECTIONS.get(request.get('connection',DEFAULT.id))
            require(connection is not None, 'invalid_provider_key')
            key = request['key']
            save_credential_file(directory, request['credential_revision'], key, connection)
        elif action == 'model':
            current = catalogue(directory)
            require(current['revision'] == request['catalogue_revision'], 'stale_model_catalogue')
            choice = {'id': request['model'], 'effort': request['effort']}
            record = next((item for item in available_models() if item['id'] == choice['id']), None)
            require(record is not None and choice['effort'] == 'medium' and
                    record['id'] == QUALIFIED_ANSWER_RECORD, 'invalid_model_assignment')
            if not (directory / models.NAME).exists():
                models.initialize(directory)
            models.assign(directory, current['revision'], {**current['assignments'], 'standard': choice},
                          available=available_models())
        elif action == 'configure':
            raw = request['limits']
            keys = ('dollars_micro', 'tokens', 'standard_staged')
            exact(raw, (*keys, 'recurring') if isinstance(raw, dict) and 'recurring' in raw else keys)
            require(raw['standard_staged'] is (limits.standard is not None), 'stale_control')
            proposed = Limits(raw['dollars_micro'], raw['tokens'], limits.advanced_reserve_micro,
                              limits.standard, limits.advanced)
            ledger._verify_binding_inventory(db)
            revision = ledger.save_spending_limits(db, row, proposed, actor=admin.account, utc=utc, month=month,
                                                   recurring=raw.get('recurring', False))
            return {'status': 'saved', 'revision': revision}
    return {'saved': True}
