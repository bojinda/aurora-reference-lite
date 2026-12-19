"""Verify fresh destinations, retain accounting history and reconcile financial authority."""

from contextlib import closing, nullcontext
from datetime import date, datetime, time as local_time, timedelta, timezone
from hashlib import file_digest, sha256
import json
import os
import time
import re
import sqlite3
import shutil
from zoneinfo import ZoneInfo

from document_intake import private_dir, read_file
from embedding_ledger import EmbeddingLedger, MIGRATION_ALLOCATION_AUDIT
from managed_backend import idle_data, require
from profile_live import FRESH_INVENTORY, schema_rows, snapshot_rows
from provider_connections import INDEPENDENT_ANTHROPIC
from openai_embeddings import PROJECT_ID
from quota_admin import EMPTY
from usage_ledger import Limits, MAX_MONEY, MAX_TOKENS, canonical, integer


# Only these tables have rows in a fresh schema-8 ledger. An additional
# recognized history table is also required to be empty, including any
# historical records unrelated to the currently displayed billing month.
BASELINE = frozenset(('control', 'quota_policy', 'live_configuration', 'live_profile_migration'))
MIGRATION_RECONCILIATION = 'migration_accounting_reconciliation'
DIGEST = re.compile(r'[0-9a-f]{64}\Z')


def verify_ledger(ledger, db):
    with closing(sqlite3.connect(':memory:')) as expected:
        expected.executescript(ledger.SCHEMA_SQL)
        require(ledger._matches_schema(db, expected), 'accounting_schema')
    require(db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
            and db.execute('PRAGMA foreign_key_check').fetchone() is None, 'accounting_schema')
    ledger._verify_binding_inventory(db)


def require_empty_ledger(ledger, *, expected=None):
    """Run within the destination's existing exclusive owner fence."""
    with ledger._transaction(read_only=True) as db:
        require_empty_state(ledger, db)
        return baseline_digest(ledger, expected)


def baseline_digest(ledger, expected=None):
    with ledger.path.open('rb') as stream:
        digest = file_digest(stream, 'sha256').hexdigest()
    require(expected is None or digest==expected, 'migration_destination_baseline_changed')
    return digest


def require_empty_state(ledger, db):
    verify_ledger(ledger, db)
    row, limits, *_ = ledger._state(db, read_only=True)
    require(row['paused'] and not row['fault'], 'accounting_not_paused')
    require(limits == Limits(0, None, 0, None, None)
            and ledger._policy(db)[1] == EMPTY
            and ledger._profiles(db) == {'standard': None, 'advanced': None},
            'migration_ledger_not_empty')
    baseline = db.execute('SELECT legacy_inventory_sha256 FROM live_profile_migration WHERE singleton=1').fetchone()
    require(baseline and baseline[0] == FRESH_INVENTORY, 'migration_ledger_not_empty')
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    for table in sorted(tables - BASELINE):
        require(re.fullmatch(r'[a-z_]+', table) is not None, 'accounting_schema')
        require(db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is None,
                'migration_ledger_not_empty')


def require_omitted_ledger(ledger, baseline, *, expected=None):
    """Accept exactly the empty destination ledger with the migration fault latched."""
    with ledger._transaction(read_only=True) as staged:
        require_parked_baseline(ledger, staged, baseline, expected)


def require_parked_baseline(ledger, staged, baseline, expected, *, allow_pause=False, query_review=None):
    with baseline._transaction(read_only=True) as original:
        require_empty_state(baseline, original)
        baseline_digest(baseline, expected)
        verify_ledger(ledger, staged)
        schema = schema_rows(original)
        require(schema_rows(staged)==schema, 'migration_ledger_not_empty')
        reviewed = None
        if query_review is not None:
            revision, policy = ledger._policy(staged)
            if 'daily_query_limit' in policy:
                from usage_ledger import account_id, opaque_id
                audit = staged.execute('SELECT * FROM quota_policy_audit LIMIT 2').fetchall()
                require(len(audit) == 1, 'migration_ledger_not_empty')
                record = audit[0]
                account_id(record['actor'])
                opaque_id(record['operation_id'])
                archived, now = query_review
                require(1 <= record['prior_revision'] < record['new_revision'] <= revision
                        and record['new_revision'] == record['prior_revision'] + 1
                        and 0 <= record['utc'] <= now
                        and record['proposed'] == canonical({'daily_policy': policy, 'prior': EMPTY, 'archived': archived}),
                        'migration_ledger_not_empty')
                reviewed = record
        for kind, table, *_ in schema:
            if kind != 'table':
                continue
            expected_rows = snapshot_rows(original, [table])[table]
            actual = sorted((list(row) for row in staged.execute(
                f'SELECT * FROM "{table}" LIMIT ?', (len(expected_rows)+1,))), key=repr)
            if table == 'control':
                fault = next(row[0] for row in original.execute('PRAGMA table_info(control)') if row[1]=='fault')
                expected_rows[0][fault] = MIGRATION_RECONCILIATION
            if reviewed is not None and table == 'quota_policy':
                continue  # Verified canonical one-time conversion above.
            if reviewed is not None and table == 'quota_policy_audit':
                continue
            if allow_pause and table == 'quota_policy' and len(actual)==1:
                revision = next(row[0] for row in original.execute('PRAGMA table_info(quota_policy)') if row[1]=='revision')
                require(actual[0][revision]>=expected_rows[0][revision], 'migration_ledger_not_empty')
                # Emergency Pause advances the existing quota revision on a paused
                # ledger. Once import is committed, a fresh review may adopt it.
                expected_rows[0][revision] = actual[0][revision]
            require(actual==expected_rows, 'migration_ledger_not_empty')


def migration_allocation(db):
    decision = EmbeddingLedger.migration_allocation(db)
    if decision is not None:
        require(isinstance(decision, dict) and
                isinstance(decision.get('period'), str) and re.fullmatch(r'[0-9]{4}-(?:0[1-9]|1[0-2])',decision['period'])
                and 'project' in decision
                and ((decision.get('allocation_kind') == INDEPENDENT_ANTHROPIC and decision['project'] is None)
                     or (decision.get('allocation_kind') in ('shared', 'independent')
                         and isinstance(decision['project'], str) and PROJECT_ID.fullmatch(decision['project']))),
                'migration_allocation_invalid')
        for key in ('historical_ledger','manifest'):
            require(isinstance(decision.get(key),str) and DIGEST.fullmatch(decision[key]), 'migration_allocation_invalid')
        for key in ('carried_cost','carried_tokens','remaining'):
            require(type(decision.get(key)) is int and decision[key]>=0, 'migration_allocation_invalid')
    return decision


def ledger_files(directory):
    """Each immutable predecessor is identified by its exact SQLite bytes."""
    paths = [directory / 'ledger.sqlite']
    ancestors = directory / 'history'
    if ancestors.exists() or ancestors.is_symlink():
        for path in sorted(private_dir(ancestors).iterdir()):
            require(path.suffix == '.sqlite' and DIGEST.fullmatch(path.stem), 'migration_history_invalid')
            paths.append(path)
    ledgers = {}
    for path in paths:
        require(path.is_file() and not path.is_symlink() and not path.stat().st_mode & 0o077,
                'migration_history_invalid')
        with path.open('rb') as source:
            digest = file_digest(source, 'sha256').hexdigest()
        require(path == paths[0] or path.stem == digest, 'migration_history_changed')
        ledgers.setdefault(digest, path)
    return ledgers


def retained_ledgers(data, manifest, expected):
    require(isinstance(manifest, str) and DIGEST.fullmatch(manifest) and
            (data/'manifest.sha256').read_text().strip()==manifest, 'migration_history_missing')
    directory = private_dir(data.parent/('migration-history-'+manifest))
    ledgers = ledger_files(directory)
    current = next(iter(ledgers))
    # The original importer retained only the single ledger. Its hash was
    # recorded in WordPress and in the approved destination allocation.
    sealed = directory/'manifest.json'
    if sealed.exists():
        raw = read_file(sealed, 16_000_000)
        require(sha256(raw).hexdigest()==manifest, 'migration_manifest_changed')
        files = json.loads(raw)['files']
        wanted = {value[1] for name, value in files.items() if name.startswith('history/') and value is not None}
        require(set(ledgers)==wanted|{files['ledger.sqlite'][1]} and current==files['ledger.sqlite'][1],
                'migration_history_changed')
    else:
        require(expected is not None and len(ledgers)==1, 'migration_history_missing')
    require(expected is None or current==expected, 'migration_history_changed')
    return ledgers


def export_history(data, bundle, expected=None):
    marker = data/'manifest.sha256'
    if not marker.exists():
        require(expected is None, 'migration_history_missing')
        return
    manifest = marker.read_text().strip()
    exported = EmbeddingLedger(bundle/'ledger.sqlite')
    with exported._transaction(read_only=True) as db:
        decision = migration_allocation(db)
        if decision:
            require(decision['manifest']==manifest, 'migration_history_changed')
            require(expected is None or decision['historical_ledger']==expected, 'migration_history_changed')
            expected = decision['historical_ledger']
        ledgers = retained_ledgers(data, manifest, expected)
        pending = db.execute('SELECT fault FROM control WHERE singleton=1').fetchone()[0]==MIGRATION_RECONCILIATION
        if pending:
            # This destination has never acquired financial authority. Its
            # empty ledger has only the administrative latch; carry the actual
            # accounting head forward unchanged, including any real holds.
            parked = private_dir(data.parent/('migration-empty-'+manifest))
            require('daily_query_limit' not in exported._policy(db)[1], 'migration_accounting_reconciliation')
            require_parked_baseline(exported, db, EmbeddingLedger(parked/'provider/live.sqlite'),
                                    None, allow_pause=True)
    if pending:
        head = next(iter(ledgers))
        shutil.copyfile(ledgers.pop(head), exported.path)
        require(baseline_digest(exported)==head, 'migration_history_changed')
    if not ledgers:
        return
    directory = bundle/'history'
    directory.mkdir(mode=0o700)
    for digest, path in ledgers.items():
        destination = directory/(digest+'.sqlite')
        shutil.copyfile(path, destination)
        destination.chmod(0o600)


def ledger_totals(bundle):
    ledgers = ledger_files(bundle)
    counts = {}
    seen = set()
    predecessors = {}
    for digest, path in ledgers.items():
        ledger = EmbeddingLedger(path)
        with ledger._transaction(read_only=True) as db:
            verify_ledger(ledger, db)
            ledger._state(db, read_only=True)
            require_drained(db)
            decision = migration_allocation(db)
            predecessors[digest] = decision['historical_ledger'] if decision else None
            if len(ledgers)>1:
                # A fork or partial copy is not a new independent receipt.
                # Identical sealed files are already counted once by digest.
                for category, sql in (
                    ('operation', 'SELECT request_id FROM requests UNION ALL SELECT id FROM embedding_operation'),
                    ('receipt', 'SELECT response_id FROM live_binding WHERE response_id IS NOT NULL UNION ALL '
                                'SELECT receipt FROM embedding_stage WHERE receipt IS NOT NULL'),
                    ('quota', 'SELECT operation_id FROM quota_policy_audit')):
                    for (identity,) in db.execute(sql):
                        key = category, identity
                        require(key not in seen, 'migration_overlapping_accounting')
                        seen.add(key)
            for (table,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
                require(re.fullmatch(r'[a-z_]+', table), 'accounting_schema')
                count = db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                counts[table] = counts.get(table, 0) + count
    digest = next(iter(ledgers))
    while digest is not None:
        require(digest in predecessors, 'migration_history_missing')
        digest = predecessors.pop(digest)
    require(not predecessors, 'migration_unrelated_accounting_history')
    return {'ledger_schema': EmbeddingLedger.SCHEMA_VERSION, 'rows': counts}


def lifetime_settlements(db):
    counts = {'settlements': 0, 'settled_cost': 0, 'settled_tokens': 0}
    for table in ('requests', 'embedding_stage'):
        row = db.execute(f'''SELECT count(*),coalesce(sum(actual_cost),0),coalesce(sum(actual_tokens),0)
            FROM {table} WHERE status='settled' ''').fetchone()
        for key, value in zip(counts, row):
            counts[key] += value
    return counts


def historical_day_window(day, zone):
    day = date.fromisoformat(day)
    zone = ZoneInfo(zone)
    return (datetime.combine(day, local_time.min, zone).astimezone(timezone.utc),
            datetime.combine(day + timedelta(days=1), local_time.min, zone).astimezone(timezone.utc))


def historical_daily_queries(db, window):
    # Historical operations store admission day labels. When a source day
    # straddles the destination boundary, count the whole overlapping bucket.
    source_zone = ZoneInfo(db.execute('SELECT timezone FROM control WHERE singleton=1').fetchone()[0])
    first = window[0].astimezone(source_zone).date()
    last = (window[1] - timedelta(microseconds=1)).astimezone(source_zone).date()
    return sum(EmbeddingLedger.local_daily_queries(db, (first + timedelta(days=i)).isoformat())
               for i in range((last - first).days + 1))


def carried_daily_queries(data, db, decision, day):
    zone = db.execute('SELECT timezone FROM control WHERE singleton=1').fetchone()[0]
    recorded = db.execute('SELECT recorded_utc FROM migration_allocation_audit WHERE singleton=1').fetchone()[0]
    transfer_day = datetime.fromtimestamp(recorded, ZoneInfo(zone)).date().isoformat()
    if transfer_day != day:
        return 0
    if decision.get('query_day_basis') == 'destination-overlap':
        count = decision.get('carried_daily_queries')
        require(decision.get('query_day') == day and type(count) is int and count >= 0,
                'migration_allocation_invalid')
        return count
    # Older decisions did not consistently record the applicable daily carry.
    # Read the sealed local histories without changing the financial decision.
    window = historical_day_window(day, zone)
    count = 0
    for path in retained_ledgers(data, decision['manifest'], decision['historical_ledger']).values():
        ledger = EmbeddingLedger(path)
        with ledger._transaction(read_only=True) as history:
            verify_ledger(ledger, history)
            count += historical_daily_queries(history, window)
    return count


def historical_usage(data, manifest, expected, month, *, window=None):
    ledgers = retained_ledgers(data, manifest, expected)
    totals = dict.fromkeys(('requests', 'operations', 'quota_audits', 'settlements', 'settled_cost',
                            'settled_tokens', 'period_questions', 'period_cost', 'period_tokens',
                            'reserved_cost', 'reserved_tokens', 'uncertain_cost', 'uncertain_tokens',
                            'active_requests'), 0)
    fault = False
    daily = 0
    for digest, path in ledgers.items():
        ledger = EmbeddingLedger(path)
        with ledger._transaction(read_only=True) as db:
            verify_ledger(ledger, db)
            row, limits, *_ = ledger._state(db, read_only=True)
            period = ledger._budget(db, month)
            decision = migration_allocation(db)
            require(not decision or decision['historical_ledger'] in ledgers, 'migration_history_missing')
            if digest == expected:
                # A previous destination's local limits already exclude its
                # carried obligations. Add them once to recover the gross basis.
                previous = decision if decision and decision['period']==month else {}
                carried_cost = previous.get('carried_cost', 0)
                carried_tokens = previous.get('carried_tokens', 0)
                defaults = {'project': decision['project'] if decision else None,
                            'allocation': limits.dollars_micro + carried_cost,
                            'total_tokens': None if limits.tokens is None else limits.tokens + carried_tokens,
                            'applicable_cost': period['settled_cost'] + carried_cost,
                            'applicable_tokens': period['settled_tokens'] + carried_tokens}
                if decision and decision['allocation_kind'] == INDEPENDENT_ANTHROPIC:
                    defaults['allocation_kind'] = INDEPENDENT_ANTHROPIC
                # An expired transfer ceiling was authority for a past period.
                # Only current recurring funding can prefill the new period.
                if decision and decision['period'] != month:
                    _, problem = ledger.spending_period(db, month, limits)
                    if problem:
                        defaults.update(allocation=None, total_tokens=None)
                timezone = row['timezone']
            if window is not None:
                daily += historical_daily_queries(db, window)
            fault |= bool(row['fault'])
            for key, value in lifetime_settlements(db).items():
                totals[key] += value
            for key, table in [('requests','requests'), ('operations','embedding_operation'), ('quota_audits','quota_policy_audit')]:
                totals[key] += db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            totals['period_questions'] += db.execute(
                "SELECT count(*) FROM requests WHERE month=? AND status='settled'", (month,)).fetchone()[0]
            totals['period_questions'] += db.execute(
                "SELECT count(*) FROM embedding_operation WHERE month=? AND kind='ask' AND status='closed'", (month,)).fetchone()[0]
            for key in ('reserved_cost','reserved_tokens','uncertain_cost','uncertain_tokens','active_requests'):
                totals[key] += period[key]
            totals['period_cost'] += period['settled_cost']
            totals['period_tokens'] += period['settled_tokens']
    return dict(totals, sha256=expected, timezone=timezone, fault=fault, daily_queries=daily), defaults


def archived_query_policy(root):
    marker = root / 'data' / 'manifest.sha256'
    if not marker.exists():
        return None
    manifest = marker.read_text().strip()
    require(DIGEST.fullmatch(manifest), 'migration_history_invalid')
    path = root / ('migration-history-' + manifest) / 'ledger.sqlite'
    with EmbeddingLedger(path)._transaction(read_only=True) as db:
        return EmbeddingLedger._policy(db)[1]


def reconciliation_review(data, ledger, db, request):
    row, limits, utc, day, month = ledger._state(db, read_only=True)
    manifest = request['manifest']
    window = historical_day_window(day, row['timezone'])
    history, defaults = historical_usage(data, manifest, request['historical_ledger'], month, window=window)
    decision = migration_allocation(db)
    result = {'history': history, 'defaults': defaults, 'period': month, 'day': day, 'timezone': row['timezone'], 'decision': decision,
              'destination_ledger': request['destination_ledger'], 'review': None}
    if row['fault']!=MIGRATION_RECONCILIATION or decision is not None or history['fault'] or history['active_requests']:
        return result
    parked = private_dir(data.parent/('migration-empty-'+manifest))
    predecessor = EmbeddingLedger(parked/'provider/live.sqlite')
    require_parked_baseline(ledger, db, predecessor, request['destination_ledger'], allow_pause=True,
                            query_review=(archived_query_policy(data.parent), utc))
    identity = [manifest, result, request['actor'], row['revision'], ledger._policy(db)[0], limits.encode()]
    result['review'] = sha256(canonical(identity).encode()).hexdigest()
    return result


def reconcile_migration(data, ledger, request):
    accepted = {key: request[key] for key in ('manifest','historical_ledger','destination_ledger','review',
        'actor','project','allocation_kind','allocation','other_cost','other_tokens','total_tokens')}
    accepted['quota_scope'] = request.get('quota_scope')
    with ledger._transaction() as db:
        if ledger._has_migration_allocation(db):
            recorded = db.execute('SELECT request FROM migration_allocation_audit WHERE singleton=1').fetchone()
            require(recorded is not None and recorded[0]==canonical(accepted), 'migration_already_reconciled')
            return {'saved': True}
        review = reconciliation_review(data, ledger, db, request)
        require(review['review'] is not None, 'migration_reconciliation_blocked')
        require(review['review']==accepted['review'], 'stale_migration_accounting_review')
        kind = accepted['allocation_kind']
        require(kind in ('shared', 'independent'), 'invalid_migration_allocation')
        project = accepted['project']
        require(isinstance(project, str) and PROJECT_ID.fullmatch(project), 'project_required')
        historical = review['history']
        require(not historical['period_questions'] or accepted['quota_scope']=='separate',
                'migration_shared_quota_unresolved')
        require(kind!='shared' or historical['timezone']==review['timezone'], 'migration_billing_period_unverified')
        known = review['defaults']
        require(kind!='shared' or (known.get('allocation_kind') != INDEPENDENT_ANTHROPIC
                                   and (not known['project'] or known['project']==project)),
                'migration_allocation_project_changed')
        carried_cost = integer(accepted['other_cost'],0,MAX_MONEY,'other_cost')
        carried_tokens = integer(accepted['other_tokens'],0,MAX_TOKENS,'other_tokens')
        if kind=='shared':
            carried_cost += known['applicable_cost']
            carried_tokens += known['applicable_tokens']
        allocation = integer(accepted['allocation'],0,MAX_MONEY,'dollar_limit')
        remaining = max(0, allocation-carried_cost)
        total_tokens = accepted['total_tokens']
        remaining_tokens = None if total_tokens is None else max(
            0,integer(total_tokens,0,MAX_TOKENS,'token_limit')-carried_tokens)
        limits = Limits(remaining, remaining_tokens, 0, None, None)
        _, _, utc, day, month = ledger._state(db, read_only=True)
        require((day, month) == (review['day'], review['period']), 'stale_migration_accounting_review')
        decision = {'period': review['period'], 'timezone': review['timezone'], 'manifest': accepted['manifest'],
                    'historical_ledger': historical['sha256'], 'destination_ledger': review['destination_ledger'],
                    'project': project, 'allocation_kind': kind, 'allocation': allocation,
                    'carried_cost': carried_cost, 'carried_tokens': carried_tokens, 'remaining': remaining,
                    'remaining_tokens': remaining_tokens, 'total_tokens': total_tokens,
                    'historical_period_cost': historical['period_cost'], 'historical_period_tokens': historical['period_tokens'],
                    'historical_period_questions': historical['period_questions'],
                    'query_day': review['day'], 'query_day_basis': 'destination-overlap',
                    'carried_daily_queries': historical['daily_queries'],
                    'other_cost': accepted['other_cost'], 'other_tokens': accepted['other_tokens'],
                    'quota_scope': accepted['quota_scope']}
        db.execute(MIGRATION_ALLOCATION_AUDIT)
        db.execute('INSERT INTO migration_allocation_audit VALUES(1,?,?,?,?)',
                   (accepted['actor'],utc,canonical(accepted),canonical(decision)))
        changed = db.execute("""UPDATE control SET limits=?, fault='', revision=revision+1
            WHERE singleton=1 AND paused=1 AND fault=?""",(limits.encode(),MIGRATION_RECONCILIATION))
        require(changed.rowcount==1,'migration_reconciliation_blocked')
        ledger._advance_fresh_baseline(db)
    return {'saved': True}


def require_empty_workspace(data):
    require({path.name for path in data.iterdir()} == {'documents','indexes','tmp','provider'},
            'migration_destination_not_empty')
    docs = data/'documents'
    require({path.name for path in docs.iterdir()} <= {'jobs', '.worker.lock', '.state.lock'}
            and not any((docs/'jobs').iterdir()) and not any((data/'indexes').iterdir()),
            'migration_documents_not_empty')
    require(not any((data/'tmp').iterdir()), 'migration_temporary_state_present')
    require({path.name for path in (data/'provider').iterdir()} == {'live.sqlite', 'owner.lock'},
            'migration_provider_not_empty')


def require_drained(db):
    require(not db.execute("SELECT 1 FROM requests WHERE status IN ('reserved','dispatched') LIMIT 1").fetchone()
            and not db.execute("SELECT 1 FROM embedding_operation WHERE status='open' LIMIT 1").fetchone(),
            'migration_accounting_busy')


def export_ledger(data, destination, *, fenced=False, expected_source=None):
    """Snapshot the live ledger in one pinned view under its existing owner fence."""
    data = private_dir(data)
    private_dir(destination.parent)
    ledger = EmbeddingLedger(data / 'provider/live.sqlite')
    deadline = time.monotonic() + 10

    def progress(*_):
        require(time.monotonic() < deadline, 'backup_deadline_exceeded')

    with (nullcontext() if fenced else idle_data(data)), ledger._transaction(read_only=True) as source:
        verify_ledger(ledger, source)
        require_drained(source)
        if expected_source is not None:
            require(baseline_digest(ledger)==expected_source, 'migration_source_changed_during_export')
        fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            with closing(sqlite3.connect(destination)) as copied:
                source.backup(copied, pages=64, progress=progress, sleep=0.05)
            with destination.open('rb') as output:
                os.fsync(output.fileno())
        except BaseException:
            destination.unlink()
            raise
