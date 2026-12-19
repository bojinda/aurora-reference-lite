"""Stage accounting in the existing transactional provider ledger."""
from dataclasses import asdict, dataclass, replace
import json

from live_execution import QUALIFICATION_RID
from openai_adapter import HEX, ID, require
from openai_embeddings import PROJECT_ID, valid_receipt
from provider_connections import (ANTHROPIC, CONNECTIONS, DEFAULT, FundingScope, HISTORICAL, INDEPENDENT_ANTHROPIC,
                                  allocation_scope, rate_connection, MESSAGES, OLLAMA)
from profile_research import _ResearchLedger
from profile_live import FRESH_INVENTORY, historical_digest
from usage_ledger import LedgerUnavailable, Limits, MessageUsage, Rates, Refused, Units, integer, opaque_id, canonical

OPEN = ('reserved','dispatched','uncertain')
# At most 128 item-limited boundaries (4096 / 32), plus at most
# 244 token-limited boundaries (each adjacent pair has at least 8193 tokens,
# and the sum over those pairs is at most twice 1,000,000), plus the final batch.
INDEX_LIMIT = 373
RECONCILIATION = """CREATE TABLE usage_reconciliation (
    operation TEXT NOT NULL,
    stage INTEGER NOT NULL CHECK(stage>=-1),
    actor INTEGER NOT NULL CHECK(actor>0),
    recorded_utc INTEGER NOT NULL,
    original_fault TEXT NOT NULL,
    decision TEXT NOT NULL CHECK(decision IN ('estimated','confirmed','no-charge')),
    reference TEXT NOT NULL,
    PRIMARY KEY(operation,stage)
)"""
MIGRATION_ALLOCATION_AUDIT = """CREATE TABLE migration_allocation_audit (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    actor INTEGER NOT NULL CHECK(actor>0),
    recorded_utc INTEGER NOT NULL,
    request TEXT NOT NULL,
    decision TEXT NOT NULL
)"""
PROVIDER_FUNDING_AUDIT = """CREATE TABLE provider_funding_audit (
    revision INTEGER PRIMARY KEY CHECK(revision>0),
    actor INTEGER NOT NULL CHECK(actor>0),
    recorded_utc INTEGER NOT NULL,
    connections TEXT NOT NULL,
    openai_project TEXT
)"""
UNCERTAIN_FAULTS = ('live_outcome_unconfirmed', 'uncertain_dispatch')
# Historical index-bucket operations keep their recorded attribution.
DIAGNOSTIC_STAGES = """CREATE TABLE diagnostic_stage_identity (
    operation TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    task TEXT NOT NULL CHECK(task IN ('embedding','protection','refinement')),
    PRIMARY KEY(operation,ordinal),
    FOREIGN KEY(operation,ordinal) REFERENCES embedding_stage(operation,ordinal)
)"""
DESCRIPTION_STAGES = DIAGNOSTIC_STAGES.replace("'refinement'", "'refinement','description'")
ORDINARY_PASSES = ((), ('protection',), ('refinement',), ('protection', 'refinement'))
EXPERIMENT_PASSES = tuple(('protection',) * protection + ('refinement',) * refinement
                          for protection in range(3) for refinement in range(3))
SEMANTIC_SCHEDULES = {current + trial for current in ORDINARY_PASSES for trial in EXPERIMENT_PASSES
                      if len(current) + len(trial) <= 4}
ASK_SCHEDULES = {(*prefix, *passes, 'answer') for prefix in ((), ('embedding',)) for passes in ORDINARY_PASSES}
DIAGNOSTIC_SCHEDULES = {(*prefix, *passes) for prefix in ((), ('embedding',)) for passes in SEMANTIC_SCHEDULES}

STAGE_OPERATIONS = {'embedding': 'embedding', 'answer': 'generation',
                    'protection': 'generation', 'refinement': 'generation', 'description': 'generation',
                    'legacy_generation': 'generation'}
SCHEMA = """
CREATE TABLE embedding_operation (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('index','ask')),
    binding TEXT NOT NULL,
    account INTEGER NOT NULL,
    day TEXT NOT NULL,
    month TEXT NOT NULL,
    revision INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('open','uncertain','closed','free'))
);
CREATE TABLE embedding_stage (
    operation TEXT NOT NULL REFERENCES embedding_operation(id),
    ordinal INTEGER NOT NULL,
    rates TEXT NOT NULL,
    limits TEXT NOT NULL,
    cost_cap INTEGER NOT NULL CHECK(cost_cap>0),
    token_cap INTEGER NOT NULL CHECK(token_cap>0),
    binding TEXT,
    status TEXT NOT NULL CHECK(status IN ('reserved','dispatched','uncertain','settled','cancelled')),
    receipt TEXT UNIQUE,
    actual TEXT,
    actual_cost INTEGER CHECK(actual_cost>=0),
    actual_tokens INTEGER CHECK(actual_tokens>=0),
    settled_month TEXT,
    PRIMARY KEY(operation,ordinal)
);
CREATE TABLE embedding_activation (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    identity TEXT NOT NULL,
    actor INTEGER NOT NULL
);
CREATE TRIGGER embedding_receipt_excludes_ordinary
BEFORE UPDATE OF receipt ON embedding_stage
WHEN EXISTS (SELECT 1 FROM live_binding WHERE response_id=NEW.receipt)
BEGIN SELECT RAISE(ABORT,'duplicate provider response'); END;
CREATE TRIGGER ordinary_receipt_excludes_embedding
BEFORE UPDATE OF response_id ON live_binding
WHEN EXISTS (SELECT 1 FROM embedding_stage WHERE receipt=NEW.response_id)
BEGIN SELECT RAISE(ABORT,'duplicate provider response'); END;
PRAGMA user_version=8;
"""


STAGE_SQL = SCHEMA[SCHEMA.index('CREATE TABLE embedding_stage'):SCHEMA.index('CREATE TABLE embedding_activation')].strip().removesuffix(';')
LOCAL_STAGE_SQL = STAGE_SQL.replace('CHECK(cost_cap>0)', 'CHECK(cost_cap>=0)')
RECEIPT_TRIGGER_SQL = SCHEMA[SCHEMA.index('CREATE TRIGGER'):SCHEMA.index('PRAGMA user_version')].strip()
RECEIPT_TRIGGERS = tuple(part + 'END;' for part in RECEIPT_TRIGGER_SQL.split('END;') if part.strip())


@dataclass(frozen=True)
class Stage:
    rates: Rates
    limits: Units
    binding: str | None
    task: str = 'embedding'

    def __post_init__(self):
        self.limits.validate()
        require(self.task in STAGE_OPERATIONS and self.task != 'legacy_generation'
                and (self.limits.output_tokens > 0) == (STAGE_OPERATIONS[self.task] == 'generation')
                and self.limits.tokens>0 and self.rates.cost(self.limits)>0 and
                (self.binding is None or HEX.fullmatch(self.binding)),'invalid_stage_bound')


def measured_usage(raw):
    values = json.loads(raw)
    return MessageUsage(**values) if 'stop_reason' in values else Units(**values)


class EmbeddingLedger(_ResearchLedger):
    allow_paused_maintenance = True
    SCHEMA_VERSION = 8
    SCHEMA_SQL = _ResearchLedger.SCHEMA_SQL.replace('PRAGMA user_version=7;', SCHEMA)

    @classmethod
    def create_initial(cls, path, zone):
        """Provision an empty paused ledger with explicit fresh history."""
        ledger = cls.create(path, zone, Limits(0, None, 0, None, None))
        with ledger._transaction() as db:
            control = db.execute('SELECT revision, limits FROM control WHERE singleton=1').fetchone()
            db.execute('INSERT INTO live_profile_migration VALUES(1,?,?,?,?,?)',
                       (FRESH_INVENTORY, historical_digest(db, fresh=True), control['revision'],
                        control['limits'], canonical(ledger._profiles(db))))
            ledger._verify_binding_inventory(db)
        return ledger

    @staticmethod
    def _quiet(db, row):
        _ResearchLedger._quiet(db,row)
        if db.execute("SELECT 1 FROM embedding_operation WHERE status IN ('open','uncertain')").fetchone():
            raise Refused('outstanding_embedding_operation')

    @staticmethod
    def _has_diagnostic_stages(db):
        return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='diagnostic_stage_identity'").fetchone() is not None

    @classmethod
    def _stage_budget(cls, db, month):
        result = {kind:{field:0 for field in (
            'settled_cost','settled_tokens','reserved_cost','reserved_tokens','uncertain_cost','uncertain_tokens')}
            for kind in ('index','ask','diagnostic','description')}
        tagged = cls._has_diagnostic_stages(db)
        kind = ("CASE WHEN o.kind='ask' OR d.task IS NULL THEN o.kind "
                "WHEN d.task='description' THEN 'description' ELSE 'diagnostic' END") if tagged else 'o.kind'
        join = 'LEFT JOIN diagnostic_stage_identity d USING(operation,ordinal)' if tagged else ''
        for row in db.execute(f"""
            SELECT {kind} AS kind,s.* FROM embedding_stage s JOIN embedding_operation o ON o.id=s.operation
            {join}
            WHERE s.status IN ('reserved','dispatched','uncertain') OR
                  (s.status='settled' AND s.settled_month=?)""",(month,)):
            if row['status']=='settled':
                state,cost,tokens = 'settled',row['actual_cost'],row['actual_tokens']
            else:
                state = 'uncertain' if row['status']=='uncertain' else 'reserved'
                cost,tokens = row['cost_cap'],row['token_cap']
            if type(cost) is not int or type(tokens) is not int or min(cost,tokens)<0:
                raise LedgerUnavailable('invalid_embedding_meter')
            result[row['kind']][state+'_cost']+=cost
            result[row['kind']][state+'_tokens']+=tokens
        return result

    @classmethod
    def _budget(cls, db, month):
        answer = super()._budget(db,month)
        parts = cls._stage_budget(db,month)
        answer.update({f'{kind}_{key}':value for kind,row in parts.items() for key,value in row.items()})
        for row in parts.values():
            for key,value in row.items():
                answer[key]+=value
                answer['used_cost' if key.endswith('_cost') else 'used_tokens']+=value
                if key.endswith('_cost'):
                    answer['standard_cost']+=value
        answer['active_requests']+=db.execute(
            "SELECT count(*) FROM embedding_operation WHERE status IN ('open','uncertain')").fetchone()[0]
        return answer

    @classmethod
    def provider_spending(cls, db, month, funding, available_global):
        ceilings = funding.get('ceilings', {})
        spending = {key: dict(settled_cost=0, reserved_cost=0, uncertain_cost=0)
                    for key in CONNECTIONS}
        for table, cap in (('requests', 'max_cost'), ('embedding_stage', 'cost_cap')):
            for row in db.execute(f"""
                SELECT rates, status, actual_cost, {cap} AS held_cost FROM {table}
                WHERE status IN ('reserved','dispatched','uncertain')
                   OR (status='settled' AND settled_month=?)""", (month,)):
                state = 'reserved' if row['status'] == 'dispatched' else row['status']
                provider = rate_connection(json.loads(row['rates'])['version']).id
                cost = row['actual_cost'] if state == 'settled' else row['held_cost']
                if type(cost) is not int or cost < 0:
                    raise LedgerUnavailable('invalid provider meter')
                if provider in spending:
                    spending[provider][state + '_cost'] += cost
        for provider, amounts in spending.items():
            ceiling = ceilings.get(provider)
            amounts['ceiling'] = ceiling
            amounts['available'] = (available_global if ceiling is None else
                                    min(available_global, max(0, ceiling - sum(
                                        amounts[key] for key in ('settled_cost', 'reserved_cost', 'uncertain_cost')))))
        return spending

    @classmethod
    def _check_provider_budget(cls, db, month, additions, *, already_reserved=False):
        funding = cls.provider_funding(db)
        if not funding or not funding.get('ceilings'):
            return
        spending = cls.provider_spending(db, month, funding, 10**12)
        for provider, addition in additions.items():
            ceiling = spending[provider]['ceiling']
            if ceiling is None:
                continue
            committed = sum(spending[provider][key]
                            for key in ('settled_cost', 'reserved_cost', 'uncertain_cost'))
            if (addition > 0 or already_reserved) and (ceiling == 0 or committed + addition > ceiling):
                raise Refused('provider_dollar_limit_' + provider)

    @staticmethod
    def provider_reservation(stages):
        additions = {}
        for stage in stages:
            key = rate_connection(stage.rates.version).id
            additions[key] = additions.get(key, 0) + stage.rates.cost(stage.limits)
        return additions

    @classmethod
    def _completed(cls, db, account, mode, kind, period):
        total = super()._completed(db,account,mode,kind,period)
        if mode=='standard':
            column = 'month' if kind=='month' else 'day'
            total += db.execute(f"SELECT count(*) FROM embedding_operation WHERE kind='ask' AND account=? "
                                f"AND {column}=? AND status='closed'",(account,period)).fetchone()[0]
        return total

    @classmethod
    def _quota(cls, db, account, mode, day, month):
        answer = super()._quota(db,account,mode,day,month)
        if mode=='standard':
            pending = db.execute("SELECT count(*) FROM embedding_operation WHERE kind='ask' AND account=? "
                                 "AND status IN ('open','uncertain')",(account,)).fetchone()[0]
            for key in ('pending','day_used','month_used'):
                answer[key]+=pending
        return answer

    @staticmethod
    def _check_new_request(db, rid):
        if db.execute('SELECT 1 FROM requests WHERE request_id=?', (rid,)).fetchone() or db.execute(
                'SELECT 1 FROM embedding_operation WHERE id=?', (rid,)).fetchone():
            raise Refused('duplicate_request')

    def start(self, rid, kind, subject, binding, stages, *, index_month_cap=None, activation=None, project=None, reviewed_period=None):
        opaque_id(rid)
        subject.validate()
        require(rid!=QUALIFICATION_RID and kind in ('index','ask','diagnostic') and HEX.fullmatch(binding)
                and (kind == 'ask' or 'administrator' in subject.roles)
                and (not subject.guest or kind == 'ask')
                and 'standard' in subject.modes,'embedding_not_permitted')
        require(1<=len(stages)<=INDEX_LIMIT and all(type(s) is Stage for s in stages),'embedding_batch_limit')
        require(all(rate_connection(s.rates.version) == DEFAULT for s in stages), 'retired_provider_assignment')
        tasks = tuple(stage.task for stage in stages)
        embedding_prefix = int(tasks[0] == 'embedding')
        bound_schedule = (bool(stages[0].binding) == bool(embedding_prefix)
                          and all(stage.binding is None for stage in stages[embedding_prefix:]))
        require((kind=='ask' and tasks in ASK_SCHEDULES and bound_schedule) or
                (kind=='index' and all(stage.binding and stage.task=='embedding' for stage in stages)) or
                (kind=='diagnostic' and tasks in DIAGNOSTIC_SCHEDULES and bound_schedule),'invalid_stage_schedule')
        maximum = sum(s.rates.cost(s.limits) for s in stages)
        tokens = sum(s.limits.tokens for s in stages)
        with self._transaction() as db:
            row,limits,_,day,month = self._state(db)
            if reviewed_period is not None:
                require((row['revision'], month) == reviewed_period, 'document_index_plan_changed')
            self._authorize_spending(db, month, limits, project=project,
                                     connections={rate_connection(s.rates.version).id for s in stages})
            self._check_provider_budget(db, month, self.provider_reservation(stages))
            self._check_new_request(db, rid)
            budget = self._budget(db,month)
            if budget['active_requests']:
                raise Refused('outstanding_live_request')
            if kind in ('ask','diagnostic'):
                active = db.execute('SELECT identity FROM embedding_activation WHERE singleton=1').fetchone()
                if active is None or active[0]!=activation:
                    raise Refused('embedding_profile_changed')
                if kind=='ask':
                    self._question_check(db,subject,day,month,1)
            else:
                used = sum(budget['index_'+key] for key in ('settled_cost','reserved_cost','uncertain_cost'))
                if type(index_month_cap) is not int or not 0 < index_month_cap <= limits.dollars_micro or used+maximum>index_month_cap:
                    raise Refused('indexing_budget')
            # Only the explicit host document build can run while browser
            # research is paused. Diagnostics still require an enabled profile.
            effective = replace(limits, standard=stages[0].rates) if kind == 'index' and limits.standard is None else limits
            self._global_check(row, effective, budget, 'standard', maximum, tokens,
                               ignore_pause=self.allow_paused_maintenance and kind == 'index')
            self._insert_operation(db,rid,'index' if kind == 'diagnostic' else kind,
                                   subject.account,binding,stages,row,day,month)
            identities = (dict(enumerate(tasks)) if kind == 'diagnostic' else
                          dict(enumerate(tasks[embedding_prefix:-1], embedding_prefix)) if kind == 'ask' else {})
            if identities:
                if not self._has_diagnostic_stages(db):
                    db.execute(DIAGNOSTIC_STAGES)
                db.executemany('INSERT INTO diagnostic_stage_identity VALUES(?,?,?)',
                               [(rid, ordinal, task) for ordinal, task in identities.items()])

    @staticmethod
    def _insert_operation(db,rid,kind,account,binding,stages,row,day,month):
        db.execute('INSERT INTO embedding_operation VALUES(?,?,?,?,?,?,?,\'open\')',
                   (rid,kind,binding,account,day,month,row['revision']))
        for i,stage in enumerate(stages):
            db.execute("""INSERT INTO embedding_stage(operation,ordinal,rates,limits,cost_cap,token_cap,binding,status)
                          VALUES(?,?,?,?,?,?,?,'reserved')""",
                       (rid,i,canonical(asdict(stage.rates)),canonical(asdict(stage.limits)),
                        stage.rates.cost(stage.limits),stage.limits.tokens,stage.binding))

    @staticmethod
    def local_daily_queries(db, day):
        direct = db.execute("""SELECT count(*) FROM requests WHERE day=?
            AND status IN ('settled','reserved','dispatched','uncertain')""", (day,)).fetchone()[0]
        staged = db.execute("""SELECT count(*) FROM embedding_operation WHERE day=? AND kind='ask'
            AND status IN ('closed','open','uncertain')""", (day,)).fetchone()[0]
        return direct + staged

    def daily_queries(self, db, day):
        decision = self.migration_allocation(db)
        local = self.local_daily_queries(db, day)
        if decision is None:
            return local
        from site_migration import carried_daily_queries
        return local + carried_daily_queries(self.path.parent.parent, db, decision, day)

    def _resume_mode_eligible(self, db, mode):
        return mode == 'standard' and 'daily_query_limit' in self._policy(db)[1]

    def _question_check(self, db, subject, day, month, extra):
        if 'standard' not in subject.modes or not (subject.guest or {'administrator', 'registered'}.intersection(subject.roles)):
            raise Refused('embedding_not_permitted')
        _, policy = self._policy(db)
        if 'daily_query_limit' not in policy:
            raise Refused('query_policy_review_required')
        limit = policy['daily_query_limit']
        if limit is not None and self.daily_queries(db,day) + extra > limit:
            raise Refused('site_daily_limit')

    def save_daily_query_limit(self, admin, operation, expected, limit, *, reviewed, archived=None):
        from quota_admin import query_policy
        from site_migration import MIGRATION_RECONCILIATION
        admin.require()
        opaque_id(operation)
        integer(expected, 1, 2**63-1, 'policy_revision')
        proposed = query_policy({'daily_query_limit': limit})
        with self._transaction() as db:
            row, _, utc, _, _ = self._state(db, read_only=True)
            pending = row['fault'] == MIGRATION_RECONCILIATION
            previous = db.execute('SELECT * FROM quota_policy_audit WHERE operation_id=?', (operation,)).fetchone()
            if previous:
                audit = json.loads(previous['proposed'])
                require((previous['actor'], previous['prior_revision'], audit.get('daily_policy')) ==
                        (admin.account, expected, proposed), 'policy_operation_conflict')
                return {'status':'already_saved','revision':previous['new_revision']}
            self._quiet(db, dict(row, fault='') if pending else row)
            self._verify_binding_inventory(db)
            revision, old = self._policy(db)
            if pending and (archived is None or 'daily_query_limit' in old):
                raise Refused('migration_accounting_reconciliation')
            if not pending:
                db.execute('UPDATE control SET last_utc=? WHERE singleton=1', (utc,))
            if revision != expected:
                raise Refused('stale_policy')
            if 'daily_query_limit' not in old and reviewed is not True:
                raise Refused('query_policy_review_required')
            updated = revision + (old != proposed)
            if updated != revision:
                db.execute('UPDATE quota_policy SET revision=?,policy=? WHERE singleton=1',
                           (updated, canonical(proposed)))
            db.execute('INSERT INTO quota_policy_audit VALUES(?,?,?,?,?,?)',
                       (operation, admin.account, utc, revision, updated,
                        canonical({'daily_policy':proposed,'prior':old,'archived':archived})))
            return {'status':'saved','revision':updated}

    def claim(self, rid, ordinal, subject, outer, stage, *, document_index=False, skipped=(), project=None):
        require(type(stage) is Stage and stage.binding is not None and stage.task != 'description' and rate_connection(stage.rates.version) == DEFAULT,'invalid_stage_bound')
        with self._transaction() as db:
            row,limits,_,day,month = self._state(db)
            self._authorize_spending(db, month, limits, project=project,
                                     connections={rate_connection(stage.rates.version).id})
            op = db.execute('SELECT * FROM embedding_operation WHERE id=?',(rid,)).fetchone()
            saved = db.execute('SELECT * FROM embedding_stage WHERE operation=? AND ordinal=?',(rid,ordinal)).fetchone()
            pending = db.execute("SELECT * FROM embedding_stage WHERE operation=? AND ordinal<? AND status!='settled'",
                                 (rid, ordinal))
            blocked = any(stage_row['status'] != 'cancelled' or stage_row['binding'] is not None
                          or stage_row['ordinal'] not in skipped
                          for stage_row in pending)
            if (op is None or op['status']!='open' or op['account']!=subject.account or op['binding']!=outer
                    or (op['day'],op['month'],op['revision'])!=(day,month,row['revision']) or blocked
                    or saved is None or saved['status']!='reserved' or saved['binding'] not in (None,stage.binding)
                    or saved['rates']!=canonical(asdict(stage.rates))
                    or not stage.limits.within(Units(**json.loads(saved['limits'])))):
                raise Refused('embedding_stage_binding_changed')
            self._check_provider_budget(db, month, {rate_connection(stage.rates.version).id: 0},
                                        already_reserved=True)
            require(self._stage_task(db, op['kind'], saved) == stage.task, 'embedding_stage_binding_changed')
            if op['kind']=='ask':
                self._question_check(db,subject,day,month,0)
            require(not document_index or (op['kind']=='index' and self._tagged_task(db, saved) is None),
                    'invalid_stage_schedule')
            effective = replace(limits, standard=stage.rates) if document_index and limits.standard is None else limits
            self._check_claim_budget(db, row, effective, month,
                                     document_index=self.allow_paused_maintenance and document_index)
            db.execute("""UPDATE embedding_stage SET status='dispatched',binding=?,limits=?,cost_cap=?,token_cap=?
                          WHERE operation=? AND ordinal=?""",(stage.binding,canonical(asdict(stage.limits)),
                       stage.rates.cost(stage.limits),stage.limits.tokens,rid,ordinal))

    @classmethod
    def _unused_selector(cls, db, rid, ordinal):
        if not cls._has_diagnostic_stages(db):
            return False
        return db.execute("""
            SELECT 1 FROM diagnostic_stage_identity d
            JOIN embedding_operation o ON o.id=d.operation
            WHERE d.operation=? AND d.ordinal=? AND d.task IN ('protection','refinement')
                AND o.status='open'
                AND NOT EXISTS (SELECT 1 FROM embedding_stage s WHERE s.operation=d.operation
                                AND s.ordinal<d.ordinal AND s.status!='settled'
                                AND (s.status!='cancelled' OR s.binding IS NOT NULL))
            """, (rid, ordinal)).fetchone() is not None

    def skip_unused_selector(self, rid, ordinal, task):
        require(task in ('protection', 'refinement'), 'invalid_stage_schedule')
        with self._transaction() as db:
            require(self._unused_selector(db, rid, ordinal) and db.execute("""
                UPDATE embedding_stage SET status='cancelled'
                WHERE operation=? AND ordinal=? AND status='reserved' AND binding IS NULL
                  AND EXISTS (SELECT 1 FROM diagnostic_stage_identity d WHERE d.operation=? AND d.ordinal=? AND d.task=?)
                """, (rid, ordinal, rid, ordinal, task)).rowcount == 1, 'invalid_stage_schedule')

    def check_stage_count(self, rid, *, project=None):
        with self._transaction(read_only=True) as db:
            row, limits, _, day, month = self._state(db, read_only=True)
            self._authorize_spending(db, month, limits, project=project)
            op = db.execute('SELECT day,month,revision,status FROM embedding_operation WHERE id=?', (rid,)).fetchone()
            if op is None or tuple(op) != (day, month, row['revision'], 'open'):
                raise Refused('accounting_period_changed')
            self._check_claim_budget(db, row, limits, month)

    def _check_claim_budget(self, db, row, limits, month, *, document_index=False):
        self._global_check(row, limits, self._budget(db, month), 'standard',
                           ignore_pause=document_index, already_reserved=True)

    def settle_stage(self,rid,ordinal,binding,receipt,actual):
        actual.validate()
        with self._transaction() as db:
            _,_,_,_,month = self._state(db)
            row = db.execute('SELECT * FROM embedding_stage WHERE operation=? AND ordinal=?',(rid,ordinal)).fetchone()
            if (row is None or row['status']!='dispatched' or row['binding']!=binding or
                    type(receipt) is not str or not 1<=len(receipt)<=192 or db.execute(
                        'SELECT 1 FROM live_binding WHERE response_id=?',(receipt,)).fetchone()):
                raise LedgerUnavailable('embedding_settlement_changed')
            kind = db.execute('SELECT kind FROM embedding_operation WHERE id=?', (rid,)).fetchone()['kind']
            task = self._stage_task(db, kind, row)
            rates = Rates(**json.loads(row['rates']))
            if (not self._valid_stage_receipt(STAGE_OPERATIONS[task], receipt, rates)
                    or rate_connection(rates.version) != DEFAULT or isinstance(actual, MessageUsage)):
                raise LedgerUnavailable('embedding_settlement_changed')
            cost = rates.cost(actual)
            db.execute("""UPDATE embedding_stage SET status='settled',receipt=?,actual=?,actual_cost=?,
                          actual_tokens=?,settled_month=? WHERE operation=? AND ordinal=?""",
                       (receipt,canonical(asdict(actual)),cost,actual.tokens,month,rid,ordinal))
            if not actual.within(Units(**json.loads(row['limits']))) or cost>row['cost_cap']:
                self._latch(db,'provider_overrun')
                return False
            return True

    def note_unmetered(self, rid, ordinal, binding, receipt):
        # Only the identity is known. finish() still holds the full obligation.
        with self._transaction() as db:
            db.execute('''UPDATE embedding_stage SET receipt=? WHERE operation=? AND ordinal=?
                          AND binding=? AND status='dispatched' AND receipt IS NULL''',
                       (receipt,rid,ordinal,binding))

    def cancel_untransmitted_stage(self, rid, ordinal, binding):
        with self._transaction() as db:
            self._state(db)
            if db.execute("UPDATE embedding_stage SET status='cancelled' WHERE operation=? AND ordinal=? "
                          "AND status='dispatched' AND binding=?", (rid, ordinal, binding)).rowcount != 1:
                raise LedgerUnavailable('dispatch_state_changed')

    @classmethod
    def _tagged_task(cls, db, stage):
        if cls._has_diagnostic_stages(db):
            row = db.execute('SELECT task FROM diagnostic_stage_identity WHERE operation=? AND ordinal=?',
                             (stage['operation'], stage['ordinal'])).fetchone()
            if row is not None:
                return row['task']
        return None

    @classmethod
    def _stage_task(cls, db, kind, stage):
        tagged = cls._tagged_task(db, stage)
        if tagged is not None:
            return tagged
        if not Units(**json.loads(stage['limits'])).output_tokens:
            return 'embedding'
        # An old index-bucket generation has no durable semantic task identity.
        return 'answer' if kind == 'ask' else 'legacy_generation'

    @staticmethod
    def _valid_stage_receipt(provider_operation, receipt, rates):
        if provider_operation == 'generation':
            return receipt.startswith(rate_connection(rates.version).receipt_prefix) and ID.fullmatch(receipt) is not None
        return valid_receipt(receipt)

    @classmethod
    def _held(cls, db):
        held = [dict(row, provider_operation='generation') for row in db.execute("""
            SELECT request_id AS operation,-1 AS stage,'answer' AS kind,max_tokens AS token_cap,max_cost AS cost_cap,
                   response_id AS receipt FROM requests JOIN live_binding USING(request_id) WHERE status='uncertain'""")]
        for row in db.execute("""
            SELECT o.kind,s.* FROM embedding_stage s JOIN embedding_operation o ON o.id=s.operation
            WHERE s.status='uncertain'"""):
            task = cls._stage_task(db, row['kind'], row)
            held.append(dict(operation=row['operation'], stage=row['ordinal'], kind=task,
                             provider_operation=STAGE_OPERATIONS[task], token_cap=row['token_cap'],
                             cost_cap=row['cost_cap'], receipt=row['receipt']))
        for stage in held:
            if not stage['receipt']:
                del stage['receipt']
        return sorted(held, key=lambda row: (row['operation'], row['stage']))

    def reconciliation_status(self):
        with self._transaction() as db:
            row,*_ = self._state(db)
            self._verify_binding_inventory(db)
            decisions = []
            if self._has_reconciliation(db):
                decisions = [dict(record) for record in db.execute("""
                    SELECT * FROM usage_reconciliation ORDER BY recorded_utc,operation,stage""")]
            return {'paused': bool(row['paused']), 'fault': row['fault'], 'held': self._held(db),
                    'decisions': decisions}

    def reconcile(self, admin, rid, ordinal, decision, reference, *, receipt=None, actual=None):
        from quota_admin import _admin
        _admin(admin)
        opaque_id(rid)
        integer(ordinal, -1, INDEX_LIMIT - 1, 'stage')
        if decision not in ('estimated', 'confirmed', 'no-charge') or type(reference) is not str or not (
                1 <= len(reference.strip()) <= 256 and reference.isprintable()):
            raise Refused('reconciliation_decision_and_reference_required')
        if decision == 'confirmed':
            if type(receipt) is not str or type(actual) not in (Units,MessageUsage):
                raise Refused('provider_receipt_and_usage_required')
            actual.validate()
            if actual.tokens == 0 or actual.tool_calls:
                raise Refused('invalid_confirmed_usage')
        elif receipt is not None or actual is not None:
            raise Refused('unexpected_provider_receipt_or_usage')
        with self._transaction() as db:
            control,_,utc,_,month = self._state(db)
            self._verify_binding_inventory(db)
            if not control['paused'] or db.execute("""
                    SELECT 1 FROM requests WHERE status IN ('reserved','dispatched')
                    UNION ALL SELECT 1 FROM embedding_operation WHERE status='open'""").fetchone():
                raise Refused('paused_quiescent_reconciliation_required')
            if not self._has_reconciliation(db):
                db.execute(RECONCILIATION)
            if db.execute('SELECT 1 FROM usage_reconciliation WHERE operation=? AND stage=?',
                          (rid, ordinal)).fetchone():
                raise Refused('operation_stage_already_reconciled')
            held = next((row for row in self._held(db) if (row['operation'],row['stage']) == (rid,ordinal)), None)
            if held is None:
                raise Refused('uncertain_stage_required')
            if ordinal == -1:
                row = db.execute('SELECT rates,bound AS limits FROM requests WHERE request_id=?', (rid,)).fetchone()
            else:
                row = db.execute('SELECT rates,limits FROM embedding_stage WHERE operation=? AND ordinal=?',
                                 (rid,ordinal)).fetchone()
            rates = Rates(**json.loads(row['rates']))
            connection = rate_connection(rates.version)
            if connection.contract == MESSAGES and decision == 'estimated':
                raise Refused('measured_usage_required')
            if decision == 'confirmed':
                if not self._valid_stage_receipt(held['provider_operation'], receipt, rates):
                    raise Refused('invalid_provider_receipt')
                if held['provider_operation'] == 'embedding' and actual.output_tokens:
                    raise Refused('invalid_embedding_usage')
                if held.get('receipt') and held['receipt'] != receipt:
                    raise Refused('invalid_provider_receipt')
                if not held.get('receipt') and db.execute("""SELECT 1 FROM live_binding WHERE response_id=?
                        UNION ALL SELECT 1 FROM embedding_stage WHERE receipt=?""", (receipt,receipt)).fetchone():
                    raise Refused('duplicate_provider_response')
                if (connection.contract == MESSAGES) != isinstance(actual, MessageUsage):
                    raise Refused('provider_meter_required')
            bound = Units(**json.loads(row['limits']))
            if decision == 'estimated':
                actual = bound
            cost = 0 if actual is None else rates.cost(actual)
            db.execute('INSERT INTO usage_reconciliation VALUES(?,?,?,?,?,?,?)',
                       (rid,ordinal,admin.account,utc,control['fault'],decision,reference.strip()))
            self._record_reconciliation(db, rid, ordinal, receipt, actual, cost, utc, month)
            if ordinal != -1:
                self._finish_in_transaction(db,rid)
            settlement_fault = ''
            if decision == 'confirmed':
                if not actual.within(bound):
                    settlement_fault = 'provider_overrun'
                elif connection.exact_count and actual.input_tokens != bound.input_tokens:
                    if held['provider_operation'] == 'embedding':
                        settlement_fault = 'embedding_meter_mismatch'
                    elif ordinal == -1:
                        settlement_fault = 'provider_count_mismatch'
                    else:
                        settlement_fault = 'answer_requires_reconciliation'
            if settlement_fault or not self._held(db):
                # Only resolve the uncertainty latch. Keep any independent fault and stay paused.
                db.execute('UPDATE control SET fault=? WHERE singleton=1 AND fault IN (?,?)',
                           (settlement_fault, *UNCERTAIN_FAULTS))
                if settlement_fault:
                    self._latch(db, settlement_fault)
            self._verify_binding_inventory(db)
            return {'operation':rid, 'stage':ordinal, 'kind':held['kind'], 'provider_operation':held['provider_operation'],
                    'decision':decision, 'tokens':actual.tokens if actual else 0,
                    'micro_usd':cost, 'paused':True, 'fault':db.execute('SELECT fault FROM control').fetchone()[0]}

    @staticmethod
    def _record_reconciliation(db, rid, ordinal, receipt, actual, cost, utc, month):
        if actual is None:
            if ordinal == -1:
                db.execute("UPDATE requests SET status='cancelled' WHERE request_id=?",(rid,))
                db.execute("UPDATE live_binding SET response_id=NULL WHERE request_id=?",(rid,))
            else:
                db.execute("UPDATE embedding_stage SET status='cancelled',receipt=NULL WHERE operation=? AND ordinal=?",(rid,ordinal))
            return
        meter = canonical(asdict(actual)), cost, actual.tokens
        if ordinal == -1:
            db.execute("""UPDATE requests SET status='settled',actual=?,actual_cost=?,actual_tokens=?,
                settled_utc=?,settled_month=? WHERE request_id=?""", (*meter,utc,month,rid))
            db.execute('UPDATE live_binding SET response_id=? WHERE request_id=?', (receipt,rid))
        else:
            db.execute("""UPDATE embedding_stage SET status='settled',actual=?,actual_cost=?,actual_tokens=?,
                settled_month=?,receipt=? WHERE operation=? AND ordinal=?""", (*meter,month,receipt,rid,ordinal))

    def finish(self,rid):
        with self._transaction() as db:
            self._state(db)
            return self._finish_in_transaction(db,rid)

    def _finish_in_transaction(self,db,rid):
        db.execute("UPDATE embedding_stage SET status='cancelled' WHERE operation=? AND status='reserved'",(rid,))
        db.execute("UPDATE embedding_stage SET status='uncertain' WHERE operation=? AND status='dispatched'",(rid,))
        statuses = {row[0] for row in db.execute('SELECT status FROM embedding_stage WHERE operation=?',(rid,))}
        if not statuses:
            raise LedgerUnavailable('missing_embedding_operation')
        if 'uncertain' in statuses:
            self._latch(db,'live_outcome_unconfirmed')
            state = 'uncertain'
        else:
            state = 'closed' if 'settled' in statuses else 'free'
        db.execute('UPDATE embedding_operation SET status=? WHERE id=?',(state,rid))
        return state

    @staticmethod
    def _unbound_baseline(db):
        return not (db.execute('SELECT 1 FROM live_research_profile LIMIT 1').fetchone() or
                    db.execute('SELECT 1 FROM live_profile_approval LIMIT 1').fetchone())

    def _advance_fresh_baseline(self, db):
        # Before the first activation this record is the paused staging
        # baseline. Keep it coherent for retained schema-8 predecessors.
        # Never rewrite a migrated or activated configuration baseline.
        if self._unbound_baseline(db):
            updated = db.execute("""
                UPDATE live_profile_migration SET
                    legacy_revision=(SELECT revision FROM control WHERE singleton=1),
                    legacy_limits=(SELECT limits FROM control WHERE singleton=1)
                WHERE singleton=1 AND legacy_inventory_sha256=?
            """, (FRESH_INVENTORY,))
            require(updated.rowcount == 1, 'legacy_stage_changed')

    def pause_managed(self, *, check=None, only_if_enabled=False):
        import sqlite3
        from contextlib import closing

        with self._transaction() as db, closing(sqlite3.connect(':memory:')) as expected:
            expected.executescript(self.SCHEMA_SQL)
            require(self._matches_schema(db, expected), 'accounting_schema')
            if check is not None:
                check()
            if only_if_enabled and db.execute('SELECT paused FROM control WHERE singleton=1').fetchone()[0]:
                return
            self._set_paused(db)
            # Fence management forms without changing the historical staged
            # control revision required by the retained schema-8 verifier.
            updated = db.execute('UPDATE quota_policy SET revision=revision+1 WHERE singleton=1')
            require(updated.rowcount == 1, 'accounting_schema')

    @staticmethod
    def interrupted(db):
        return (_ResearchLedger.interrupted(db) or
                db.execute("SELECT 1 FROM embedding_operation WHERE status='open' LIMIT 1").fetchone() is not None)

    def recover_interrupted(self):
        """Caller holds the exclusive owner lock for the whole operation."""
        with self._transaction(read_only=True) as db:
            interrupted = self.interrupted(db)
        return self.recover_owner() if interrupted else None

    def enable_indexed(self, admin, activation, *, check=None):
        def register(db, row):
            self._quiet(db, row)
            db.execute('INSERT OR REPLACE INTO embedding_activation VALUES(1,?,?)',
                       (activation.authorization_identity, admin.account))

        self.enable(admin, activation.plan, on_enable=register, check=check, project=activation.allocation_scope)

    def recover_owner(self):
        cancelled, held = super().recover_owner()
        with self._transaction() as db:
            self._state(db)
            reserved = db.execute("SELECT count(*) FROM embedding_stage WHERE status='reserved'").fetchone()[0]
            for row in db.execute("SELECT id FROM embedding_operation WHERE status IN ('open','uncertain')").fetchall():
                self._finish_in_transaction(db,row[0])
            uncertain = db.execute("SELECT count(*) FROM embedding_stage WHERE status='uncertain'").fetchone()[0]
        return {'legacy_cancelled_requests': cancelled, 'legacy_newly_held_requests': held,
                'staged_cancelled_stages': reserved, 'staged_uncertain_stages': uncertain}

    def _verify_binding_inventory(self,db):
        super()._verify_binding_inventory(db)
        self._verify_staged_inventory(db)

    @staticmethod
    def _has_reconciliation(db):
        return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='usage_reconciliation'").fetchone() is not None

    @staticmethod
    def _has_description_stages(db):
        row = db.execute("SELECT sql FROM sqlite_schema WHERE name='diagnostic_stage_identity'").fetchone()
        return row is not None and row[0] == DESCRIPTION_STAGES

    @staticmethod
    def _has_migration_allocation(db):
        return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='migration_allocation_audit'").fetchone() is not None

    @classmethod
    def migration_allocation(cls, db):
        if not cls._has_migration_allocation(db):
            return None
        row = db.execute('SELECT decision FROM migration_allocation_audit WHERE singleton=1').fetchone()
        if row is None:
            raise LedgerUnavailable('migration_allocation_audit_missing')
        return json.loads(row[0])

    @staticmethod
    def _allocation_ceiling(decision, month):
        if month == decision['period']:
            return decision['remaining'], decision['remaining_tokens']
        ongoing = decision.get('ongoing')
        if ongoing is None or month < ongoing['from_period']:
            raise Refused('migration_allocation_expired')
        return ongoing['dollars_micro'], ongoing['tokens']

    @classmethod
    def spending_period(cls, db, month, limits):
        decision = cls.migration_allocation(db)
        if decision is None:
            return limits, None
        try:
            cls._check_allocation_ceiling(limits, *cls._allocation_ceiling(decision, month))
        except Refused as exc:
            return replace(limits, dollars_micro=0, tokens=0), exc.reason
        return limits, None

    @staticmethod
    def _migration_scope(decision):
        project = decision['project']
        if decision['allocation_kind'] == INDEPENDENT_ANTHROPIC:
            require(project is None, 'migration_allocation_invalid')
            return ANTHROPIC.id
        require(project is not None, 'migration_allocation_invalid')
        return project

    @staticmethod
    def _has_provider_funding(db):
        return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='provider_funding_audit'").fetchone() is not None

    @staticmethod
    def _valid_funding(connections, project):
        return (type(connections) is list and all(type(c) is str and c in (DEFAULT.id, ANTHROPIC.id) for c in connections)
                and len(set(connections)) == len(connections)
                and (type(project) is str and PROJECT_ID.fullmatch(project) is not None
                     if DEFAULT.id in connections else project is None))

    @classmethod
    def provider_funding(cls, db):
        if not cls._has_provider_funding(db):
            return None
        row = db.execute('SELECT revision,connections,openai_project FROM provider_funding_audit ORDER BY revision DESC LIMIT 1').fetchone()
        if row is None:
            raise LedgerUnavailable('provider_funding_unavailable')
        try:
            stored = json.loads(row['connections'])
            connections, ceilings = ((stored.get('connections'), stored.get('ceilings'))
                                     if isinstance(stored, dict) else (stored, {}))
        except (ValueError, TypeError):
            raise LedgerUnavailable('provider_funding_unavailable') from None
        if (not cls._valid_funding(connections, row['openai_project']) or not cls._valid_ceilings(ceilings)
                or row['revision'] > db.execute(
                'SELECT revision FROM control WHERE singleton=1').fetchone()[0]):
            raise LedgerUnavailable('provider_funding_unavailable')
        result = {'connections': connections, 'openai_project': row['openai_project']}
        if ceilings:
            result['ceilings'] = ceilings
        return result

    @staticmethod
    def _valid_ceilings(ceilings):
        return (type(ceilings) is dict and all(
            key in (DEFAULT.id, ANTHROPIC.id) and type(value) is int and 0 <= value <= 10**12
            for key, value in ceilings.items()))

    @classmethod
    def funding_display(cls, db):
        explicit = cls.provider_funding(db)
        if explicit is not None:
            return dict(connections=[key for key in explicit['connections'] if key == DEFAULT.id],
                        openai_project=explicit['openai_project'], source='reviewed',
                        ceilings={key:value for key,value in explicit.get('ceilings', {}).items() if key == DEFAULT.id})
        decision = cls.migration_allocation(db)
        if decision is None:
            return dict(connections=[], openai_project=None, source='default')
        project = decision['project']
        return dict(connections=[DEFAULT.id] if project else [],
                    openai_project=project, source='migration')

    def save_provider_funding(self, db, row, *, actor, utc, connections, project, ceilings=None):
        self._quiet(db, row)
        require(row['paused'] and not row['fault'], 'paused_fault_free_required')
        require(self._valid_funding(connections, project) and set(connections) <= {DEFAULT.id}, 'invalid_provider_funding')
        decision = self.migration_allocation(db)
        require(not connections or decision is None or decision['allocation_kind'] != INDEPENDENT_ANTHROPIC,
                'migration_allocation_anthropic_only')
        self._verify_binding_inventory(db)
        previous = self.provider_funding(db)
        if ceilings is None:
            ceilings = {key:value for key,value in (previous or {}).get('ceilings', {}).items() if key == DEFAULT.id}
        require(self._valid_ceilings(ceilings) and set(ceilings) <= {DEFAULT.id}, 'invalid_provider_funding')
        stored = sorted(connections)
        if ceilings:
            stored = {'connections': stored, 'ceilings': ceilings}
        if (previous is not None and set(previous['connections']) == set(connections)
                and previous['openai_project'] == project and previous.get('ceilings', {}) == ceilings):
            return {'saved': True}
        if previous is None:
            db.execute(PROVIDER_FUNDING_AUDIT)
        revision = row['revision'] + 1
        db.execute('INSERT INTO provider_funding_audit VALUES(?,?,?,?,?)',
                   (revision, actor, utc, canonical(stored), project))
        db.execute('UPDATE control SET revision=? WHERE singleton=1', (revision,))
        self._advance_fresh_baseline(db)
        return {'saved': True}

    @classmethod
    def check_migration_project(cls, db, project):
        # The legacy parameter carries the funding scope. Only real project
        # IDs are ever passed to request adapters as OpenAI project headers.
        decision = cls.migration_allocation(db)
        legacy = project.legacy if isinstance(project, FundingScope) else project
        if decision is not None and legacy != cls._migration_scope(decision):
            reason = ('migration_allocation_anthropic_only' if decision['allocation_kind'] == INDEPENDENT_ANTHROPIC
                      else 'migration_allocation_project_changed')
            raise Refused(reason)
        return decision

    @staticmethod
    def _check_allocation_ceiling(limits, dollars, tokens):
        if limits.dollars_micro > dollars or (tokens is not None and
                                               (limits.tokens is None or limits.tokens > tokens)):
            raise Refused('migration_allocation_exceeded')

    @classmethod
    def _authorize_spending(cls, db, month, limits, *, project=None, connections=()):
        funding = cls.provider_funding(db)
        if isinstance(project, FundingScope):
            scope = project
        elif project is not None:
            scope = allocation_scope(project, (DEFAULT.id,))
        else:
            scope = allocation_scope(None, ())
        required = scope.connections | set(connections)
        require(required <= {DEFAULT.id}, 'retired_provider_assignment')
        if funding is None:
            decision = cls.check_migration_project(db, allocation_scope(scope.project, required)
                                                   if isinstance(project, FundingScope) else project)
            if decision is None:
                raise Refused('funding_openai_not_authorized')
        else:
            decision = cls.migration_allocation(db)
            require(decision is None or decision['allocation_kind'] != INDEPENDENT_ANTHROPIC,
                    'migration_allocation_anthropic_only')
            if not required or not required <= set(funding['connections']):
                if DEFAULT.id in required and DEFAULT.id not in funding['connections']:
                    raise Refused('funding_openai_not_authorized')
                raise Refused('provider_funding_not_authorized')
            if DEFAULT.id in required and (scope.project is None or scope.project != funding['openai_project']):
                raise Refused('funding_openai_project_changed')
        if decision is not None:
            cls._check_allocation_ceiling(limits, *cls._allocation_ceiling(decision, month))

    def save_spending_limits(self, db, row, proposed, *, actor, utc, month, recurring=False):
        """Save limits under the current owner and control revision, with explicit renewal authority."""
        self._quiet(db, row)
        encoded = proposed.encode()
        decision = self.migration_allocation(db)
        if type(recurring) is not bool:
            raise Refused('invalid_request')
        # After the first explicit renewal, ordinary administrator ceiling
        # edits maintain the same recurring project allocation.
        ongoing = decision.get('ongoing') if decision else None
        if ongoing and month >= ongoing['from_period'] and encoded != row['limits']:
            recurring = True
        if recurring:
            if decision is None or month <= decision['period']:
                raise Refused('migration_recurring_period')
            decision['ongoing'] = {'actor': actor, 'authorized_utc': utc, 'from_period': month,
                                   'dollars_micro': proposed.dollars_micro, 'tokens': proposed.tokens}
            db.execute('UPDATE migration_allocation_audit SET decision=? WHERE singleton=1',
                       (canonical(decision),))
        elif decision is not None:
            self._check_allocation_ceiling(proposed, *self._allocation_ceiling(decision, month))
        revision = row['revision']
        if recurring or encoded != row['limits']:
            db.execute('UPDATE control SET limits=?, revision=revision+1 WHERE singleton=1',
                       (encoded,))
            self._advance_fresh_baseline(db)
            revision += 1
        return revision

    @staticmethod
    def _local_stages(db):
        return db.execute("SELECT sql FROM sqlite_schema WHERE name='embedding_stage'").fetchone()[0] == LOCAL_STAGE_SQL

    @staticmethod
    def _historical_stage_schema(db):
        # Used only on the empty reference database for schema comparison.
        for trigger in ('embedding_receipt_excludes_ordinary', 'ordinary_receipt_excludes_embedding'):
            db.execute(f'DROP TRIGGER {trigger}')
        db.execute('DROP TABLE embedding_stage')
        db.execute(LOCAL_STAGE_SQL)
        for trigger in RECEIPT_TRIGGERS:
            db.execute(trigger)

    def _matches_schema(self, db, expected):
        if self._local_stages(db):
            self._historical_stage_schema(expected)
        if self._has_migration_allocation(db):
            expected.execute(MIGRATION_ALLOCATION_AUDIT)
        if self._has_provider_funding(db):
            expected.execute(PROVIDER_FUNDING_AUDIT)
        if self._has_reconciliation(db):
            expected.execute(RECONCILIATION)
        if self._has_diagnostic_stages(db):
            expected.execute(DESCRIPTION_STAGES if self._has_description_stages(db) else DIAGNOSTIC_STAGES)
        return super()._matches_schema(db, expected)

    @classmethod
    def _verify_staged_inventory(cls, db):
        cls.provider_funding(db)
        estimates = set()
        if cls._has_reconciliation(db):
            audited = db.execute("""SELECT a.*, COALESCE(s.status,r.status) AS status,
                COALESCE(s.receipt,b.response_id) AS receipt,
                COALESCE(s.actual,r.actual) AS actual, COALESCE(s.limits,r.bound) AS cap
                FROM usage_reconciliation a
                LEFT JOIN embedding_stage s ON s.operation=a.operation AND s.ordinal=a.stage
                LEFT JOIN requests r ON r.request_id=a.operation AND a.stage=-1
                LEFT JOIN live_binding b ON b.request_id=r.request_id""")
            for row in audited:
                if row['decision'] == 'estimated':
                    valid = row['status']=='settled' and row['receipt'] is None and row['actual']==row['cap']
                    estimates.add((row['operation'],row['stage']))
                elif row['decision'] == 'confirmed':
                    valid = row['status']=='settled' and bool(row['receipt'])
                else:
                    valid = row['status']=='cancelled' and row['receipt'] is None
                if not valid:
                    raise LedgerUnavailable('invalid_usage_reconciliation')
        if db.execute('SELECT 1 FROM live_binding l JOIN embedding_stage s ON s.receipt=l.response_id').fetchone():
            raise LedgerUnavailable('duplicate_provider_response')
        if db.execute("SELECT 1 FROM embedding_stage s LEFT JOIN embedding_operation o ON o.id=s.operation "
                      "WHERE o.id IS NULL").fetchone():
            raise LedgerUnavailable('orphaned_embedding_stage')
        if db.execute('SELECT 1 FROM requests r JOIN embedding_operation o ON o.id=r.request_id').fetchone():
            raise LedgerUnavailable('duplicate_embedding_operation')
        tagged = {}
        if cls._has_diagnostic_stages(db):
            for row in db.execute("""
                    SELECT d.*,s.status,o.kind FROM diagnostic_stage_identity d
                    LEFT JOIN embedding_stage s USING(operation,ordinal)
                    LEFT JOIN embedding_operation o ON o.id=d.operation ORDER BY d.operation,d.ordinal"""):
                if row['status'] is None or row['kind'] not in ('index', 'ask'):
                    raise LedgerUnavailable('orphaned_diagnostic_stage')
                tagged.setdefault(row['operation'], {})[row['ordinal']] = row['task']
        for operation in db.execute('SELECT * FROM embedding_operation'):
            rows = db.execute('SELECT * FROM embedding_stage WHERE operation=? ORDER BY ordinal',(operation['id'],)).fetchall()
            statuses = {r['status'] for r in rows}
            if (not rows or [r['ordinal'] for r in rows]!=list(range(len(rows)))
                    or ('uncertain' in statuses) != (operation['status']=='uncertain')
                    or operation['status']=='closed' and ('settled' not in statuses or statuses.intersection(OPEN))
                    or operation['status']=='free' and statuses!={'cancelled'}):
                raise LedgerUnavailable('invalid_embedding_stage_inventory')
            identities = tagged.get(operation['id'])
            ask = operation['kind'] == 'ask'
            if operation['account'] <= 0 and not (ask and -(2**60) <= operation['account'] < 0):
                raise LedgerUnavailable('invalid_embedding_account')
            if ask:
                passes = identities or {}
                prefix = ('embedding',) if not Units(**json.loads(rows[0]['limits'])).output_tokens else ()
                ask_tasks = (*prefix, *passes.values(), 'answer')
                if (ask_tasks not in ASK_SCHEDULES or len(rows) != len(ask_tasks)
                        or list(passes) != list(range(len(prefix), len(rows) - 1))):
                    raise LedgerUnavailable('invalid_ask_schedule')
            if not ask and identities is not None and (list(identities) != list(range(len(rows)))
                    or (tuple(identities.values()) != ('description',)
                        and tuple(identities.values()) not in DIAGNOSTIC_SCHEDULES)):
                raise LedgerUnavailable('invalid_diagnostic_schedule')
            for r in rows:
                rates = Rates(**json.loads(r['rates']))
                bound = Units(**json.loads(r['limits']))
                if ask or identities is not None:
                    task = ask_tasks[r['ordinal']] if ask else identities[r['ordinal']]
                    if (bound.output_tokens > 0) != (STAGE_OPERATIONS[task] == 'generation'):
                        raise LedgerUnavailable('invalid_embedding_stage_cap')
                if bound.tokens!=r['token_cap'] or rates.cost(bound)!=r['cost_cap']:
                    raise LedgerUnavailable('invalid_embedding_stage_cap')
                if r['status']=='settled':
                    actual = measured_usage(r['actual'])
                    estimated = (operation['id'],r['ordinal']) in estimates
                    if (rate_connection(rates.version).contract == MESSAGES and
                            (not isinstance(actual, MessageUsage) or not r['receipt'] or
                             not cls._valid_stage_receipt('generation', r['receipt'], rates))):
                        raise LedgerUnavailable('invalid_embedding_stage_meter')
                    if (not (r['receipt'] or estimated) or not r['settled_month'] or
                            actual.tokens!=r['actual_tokens'] or rates.cost(actual)!=r['actual_cost']):
                        raise LedgerUnavailable('invalid_embedding_stage_meter')
                elif (any(r[k] is not None for k in ('settled_month','actual','actual_tokens','actual_cost'))
                      or r['receipt'] is not None and not (
                          r['status'] in ('dispatched','uncertain') and rate_connection(rates.version).contract==MESSAGES
                          and cls._valid_stage_receipt('generation',r['receipt'],rates))):
                    raise LedgerUnavailable('unexpected_embedding_stage_meter')

    @classmethod
    def _check_bound_spending(cls, db, month, rates, maximum, *, already_reserved=False):
        cls._check_provider_budget(db, month, {rate_connection(rates.version).id: maximum},
                                   already_reserved=already_reserved)

    def reserve_bound(self,rid,*args,**kwargs):
        # The same exclusive owner lock covers the precheck and superclass
        # transaction, so ordinary and embedding-aware Ask cannot reuse IDs.
        with self._transaction() as db:
            if db.execute('SELECT 1 FROM embedding_operation WHERE id=?',(rid,)).fetchone():
                raise Refused('duplicate_request')
            if db.execute("SELECT 1 FROM embedding_operation WHERE status IN ('open','uncertain')").fetchone():
                raise Refused('outstanding_embedding_operation')
        return super().reserve_bound(rid,*args,**kwargs)
