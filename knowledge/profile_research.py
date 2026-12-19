"""Ordinary Standard research using the existing exclusive live owner.

An administrator selects a profile once. Each question is independently
authorized and reserved; it does not create an operator qualification grant.
Schema 7 extends the same ledger. No automatic migration or activation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json

import execution_profile as ep
import model_catalogue as models
import openai_adapter as adapter
from provider_connections import DEFAULT, HISTORICAL
import profile_authority as pa
import profile_https as wire
from profile_live import (ProfileProviderOwner, _QualificationLedger,
                          require)
from profile_snapshot import inputs_from_php
from live_execution import Authority, ExecutionResult, Target, digest, QUALIFICATION_RID
from quota_admin import _admin
from usage_ledger import Limits, Units, Refused, canonical, account_id

CONTRACT = 'ordinary-profile-research-v1'
EXTENSION = '''
CREATE TABLE live_research_profile (
    profile_identity TEXT PRIMARY KEY,
    document TEXT NOT NULL,
    actor INTEGER NOT NULL,
    activated_utc INTEGER NOT NULL
);
CREATE TABLE live_research_request (
    request_id TEXT PRIMARY KEY,
    profile_identity TEXT NOT NULL,
    binding_json TEXT NOT NULL
);
PRAGMA user_version=7;
'''


STANDARD_CHOICES = frozenset((model, effort) for _,model,effort in wire.PUBLISHED_CHOICES)


def supported(plan):
    require(type(plan) is ep.ProfilePlan and plan.mode == 'standard' and
            ((plan.profile.model, plan.profile.reasoning_effort) in STANDARD_CHOICES),
            'ordinary_profile_unavailable')
    wire._check_plan(plan)


def saved_profile(identity, raw):
    """Validate the non-secret profile record without retaining prompt text."""
    v = adapter.decode(raw.encode('utf-8'), 16384)
    require(set(v) == {'contract', 'mode', 'catalogue_revision', 'model_revision',
        'connection', 'request_contract', 'credential_revision', 'policy_save_revision',
        'core_sha256', 'policy_sha256', 'instructions_sha256', 'profile'} and
        canonical(v) == raw and digest(v) == identity and ep._hex(identity) and
        v['contract'] == ep.PLAN_CONTRACT and v['mode'] == 'standard' and
        v['connection'] in HISTORICAL and v['request_contract'] == HISTORICAL[v['connection']].contract and
        all(ep._revision(v[k]) for k in ('catalogue_revision', 'policy_save_revision')) and
        all(ep._hex(v[k]) for k in ('model_revision', 'credential_revision', 'core_sha256',
                                   'policy_sha256', 'instructions_sha256')),
        'ordinary_profile_record_invalid')
    profile = adapter.Profile.from_dict(v['profile'])
    require(profile.rate_version == HISTORICAL[v['connection']].rate_prefix + v['model_revision'] and
            ((profile.model, profile.reasoning_effort) in STANDARD_CHOICES or v['connection'] != DEFAULT.id),
            'ordinary_profile_record_invalid')
    return v, profile


@dataclass(frozen=True)
class _ResearchAssociation:
    bound: ep.BoundDraft = field(repr=False)
    authority: Authority
    collection: str
    counted: ep.BoundPrepared | None = field(default=None, repr=False)

    def validate(self, rid, draft, authority, count, prepared=None):
        supported(self.bound.plan)
        b = self.bound.binding
        require(rid == b.request_id and rid != QUALIFICATION_RID and
                draft == self.bound.draft and count == self.bound.count_bytes and
                authority == self.authority and authority.target == Target(
                    self.bound.plan.mode, self.collection, b.evidence_sha256, b.request_sha256),
                'request_binding_changed')
        authority.validate(authority.target)
        if prepared is not None:
            require(type(self.counted) is ep.BoundPrepared and self.counted.binding == b and
                    self.counted.prepared == prepared and prepared.draft == draft,
                    'count_binding_mismatch')

    def document(self):
        return canonical({'contract': CONTRACT, 'account': self.authority.subject.account,
                          'authority_digest': digest(asdict(self.authority)),
                          'count_binding': asdict(self.bound.binding)})


class _ResearchLedger(_QualificationLedger):
    SCHEMA_VERSION = 7
    SCHEMA_SQL = _QualificationLedger.SCHEMA_SQL.replace('PRAGMA user_version=6;', EXTENSION)

    def _ordinary_inventory(self, db):
        profiles = {}
        for row in db.execute('SELECT * FROM live_research_profile'):
            value, profile = saved_profile(row['profile_identity'], row['document'])
            account_id(row['actor'])
            require(type(row['activated_utc']) is int and 0 < row['activated_utc'] < 2**53,
                    'ordinary_profile_record_invalid')
            profiles[row['profile_identity']] = (value, profile)
        seen = set()
        for row in db.execute('SELECT p.*, r.account, r.mode, r.rates, b.body_digest, b.count_digest, '
                'b.profile_digest, b.authority_digest, b.model FROM live_research_request p '
                'LEFT JOIN requests r USING(request_id) LEFT JOIN live_binding b USING(request_id)'):
            value, profile = profiles[row['profile_identity']]
            document = json.loads(row['binding_json'])
            require(set(document) == {'contract', 'account', 'authority_digest', 'count_binding'} and
                    document['contract'] == CONTRACT and canonical(document) == row['binding_json'],
                    'ordinary_request_inventory_changed')
            account_id(document['account'])
            b = ep.CountBinding(**document['count_binding'])
            require(b.request_id == row['request_id'] and b.request_id != QUALIFICATION_RID and
                    b.profile_identity == row['profile_identity'] and
                    b.request_sha256 == row['body_digest'] and b.count_sha256 == row['count_digest'] and
                    all(ep._hex(getattr(b, k)) for k in ('profile_identity', 'request_sha256',
                        'count_sha256', 'evidence_sha256', 'citations_sha256')) and
                    row['account'] == document['account'] and ep._hex(document['authority_digest']) and
                    row['authority_digest'] == document['authority_digest'] and
                    row['mode'] == value['mode'] and row['model'] == profile.model and
                    row['profile_digest'] == digest(asdict(profile)) and
                    row['rates'] == canonical(asdict(profile.rates)),
                    'ordinary_request_inventory_changed')
            seen.add(b.request_id)
        return seen, {key: value[0]['mode'] for key, value in profiles.items()}

    @classmethod
    def _profile_key(cls, profile, association=None):
        if type(association) is _ResearchAssociation:
            supported(association.bound.plan)
            require(association.bound.plan.profile == profile, 'live_profile_mismatch')
            return association.bound.plan.identity
        return super()._profile_key(profile, association)

    @staticmethod
    def _registered(db, plan):
        row = db.execute('SELECT document FROM live_research_profile WHERE profile_identity=?',
                         (plan.identity,)).fetchone()
        require(row is not None and row[0] == canonical(plan.identity_document()), 'profile_not_enabled')

    def enable(self, admin, plan, *, on_enable=None, check=None, project=None):
        _admin(admin); supported(plan)
        with self._transaction() as db:
            row, old, utc, day, month = self._state(db)
            self._verify_binding_inventory(db)
            require(not row['fault'], 'accounting_fault')
            self._authorize_spending(db, month, old, project=project)
            if check is not None:
                check(db, row, old, day, month)
            require(db.execute("SELECT 1 FROM requests WHERE status IN ('reserved','dispatched','uncertain') LIMIT 1").fetchone() is None,
                    'outstanding_live_request')
            if on_enable is None and not row['paused'] and self._profiles(db)['standard'] == plan.identity:
                # Repeated delivery of the same enable operation is harmless.
                self._registered(db, plan)
                return
            require(old.advanced is None and old.advanced_reserve_micro == 0, 'ordinary_profile_unavailable')
            limits = Limits(old.dollars_micro, old.tokens, old.advanced_reserve_micro, plan.profile.rates, None)
            require(self._resume_mode_eligible(db, 'standard'), 'quota_disabled')
            maximum = Units(plan.profile.max_input_tokens, plan.profile.max_output_tokens)
            self._global_check(row, limits, self._budget(db, month), 'standard',
                               plan.profile.rates.cost(maximum), maximum.tokens, ignore_pause=True)
            document = canonical(plan.identity_document())
            saved = db.execute('SELECT document FROM live_research_profile WHERE profile_identity=?',
                               (plan.identity,)).fetchone()
            require(saved is None or saved[0] == document, 'ordinary_profile_record_invalid')
            if saved is None:
                db.execute('INSERT INTO live_research_profile VALUES(?,?,?,?)',
                           (plan.identity, document, admin.account, utc))
            if on_enable is not None:
                on_enable(db, row)
            self._register_rates(db, limits)
            db.execute('UPDATE live_configuration SET profiles=? WHERE singleton=1',
                       (canonical({'standard': plan.identity, 'advanced': None}),))
            db.execute('UPDATE control SET limits=?,revision=revision+1,paused=0 WHERE singleton=1',
                       (limits.encode(),))

    def current(self, plan, *, project=None):
        with self._transaction() as db:
            row, limits, _, _, month = self._state(db)
            self._authorize_spending(db, month, limits, project=project)
            self._verify_binding_inventory(db)
            require(not row['paused'], 'paused')
            require(not row['fault'], 'accounting_fault')
            self._registered(db, plan)
            require(self._profiles(db)['standard'] == plan.identity and
                    limits.standard == plan.profile.rates, 'profile_changed')

    def _extra_binding(self, db, rid, draft, authority, count, association, *, insert=False,
                       prepared=None, settlement=False):
        require(type(association) is _ResearchAssociation, 'live_association_required')
        association.validate(rid, draft, authority, count, prepared)
        self._registered(db, association.bound.plan)
        value = (association.bound.plan.identity, association.document())
        if insert:
            db.execute('INSERT INTO live_research_request VALUES(?,?,?)', (rid, *value))
        else:
            row = db.execute('SELECT profile_identity,binding_json FROM live_research_request WHERE request_id=?',
                             (rid,)).fetchone()
            require(row is not None and tuple(row) == value, 'request_binding_changed')

    def _settlement_extra(self, db, rid, prepared, association):
        self._extra_binding(db, rid, prepared.draft, association.authority, association.bound.count_bytes,
                            association, prepared=prepared, settlement=True)
        row = db.execute('SELECT body_digest,count_digest,profile_digest,authority_digest,model '
                         'FROM live_binding WHERE request_id=?', (rid,)).fetchone()
        require(row is not None and tuple(row) == self._binding(prepared.draft, association.authority,
                    association.bound.count_bytes), 'settlement_binding_changed')


def research_plan(policy, catalogue, credential):
    plan = inputs_from_php(policy, catalogue, credential).plan('standard')
    supported(plan)
    return plan


class ResearchOwner(ProfileProviderOwner):
    """Existing owner, transport and accounting with ordinary profile admission."""
    _ledger_type = _ResearchLedger

    @property
    def provider_project(self):
        return None

    def _plan(self, policy):
        catalogue, credential = self._provider()
        return research_plan(policy, catalogue, credential)

    def _status(self, plan, *, require_allocation=False):
        with self._ledger._transaction() as db:
            row, limits, _, _, month = self._ledger._state(db)
            self._ledger._verify_binding_inventory(db)
            allocation_valid = True
            try:
                self._ledger._authorize_spending(db, month, limits, project=self.provider_project)
            except Refused:
                if require_allocation:
                    raise
                allocation_valid = False
            selected = self._ledger._profiles(db)['standard']
            outstanding = db.execute("SELECT COUNT(*) FROM requests WHERE status IN ('reserved','dispatched','uncertain')").fetchone()[0]
            fault = bool(row['fault'] or self._broken)
            return {'schema': 1, 'paused': bool(row['paused']), 'fault': fault,
                'outstanding': outstanding,
                'enabled': selected == plan.identity and not row['paused'] and not fault and allocation_valid,
                'profile_identity': plan.identity, 'active_profile_identity': selected,
                'model': plan.profile.model, 'reasoning_effort': plan.profile.reasoning_effort}

    def execute_research(self, intent, exchange, *, check_activation=None):
        require(type(intent) is pa.ResearchIntent, 'research_authority_required')
        require(intent.mode == 'standard', 'ordinary_profile_unavailable')
        if intent.free:
            return ExecutionResult(intent.request_id, 'free', 'no_generation_required')
        evidence = intent.evidence
        adapter.evidence_data(evidence)
        with self._operation():
            require(not self._broken, 'live_owner_fault')
            session = pa.AuthoritySession(intent, exchange, self._provider)
            try:
                bound = session.bound
                supported(bound.plan)
                project = self.provider_project
                self._ledger.current(bound.plan, project=project)
                session.read_current('standard', 'before_reserve')
                authority = session.authorize(session.target, 'before_reserve')
                if check_activation is not None:
                    check_activation()
                association = _ResearchAssociation(bound, authority, evidence['collection'])
                try:
                    self._ledger.reserve_bound(bound.request_id, bound.draft, authority,
                                               bound.count_bytes, association=association, project=project)
                except Refused:
                    raise
                except Exception:
                    return self._unknown(bound.request_id)
                # Request-local authority deadlines bound ordinary dispatch.
                return self._execute_reserved(intent, session, association,
                                              check_activation=check_activation, project=project)
            finally:
                session.close()
