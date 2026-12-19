"""Profile provider execution and validation of retained ledger schemas."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import json
import sqlite3
from contextlib import closing

import execution_profile as ep
import openai_adapter as adapter
import model_catalogue as models
import profile_https as wire
from provider_management import credential_revision
from live_execution import (ExecutionResult, LiveOwner,
                            _LiveLedger, QUALIFICATION_RID, digest)
from usage_ledger import (LedgerUnavailable, Limits, Refused, canonical,
                          opaque_id, account_id, MODES)

CONTRACT = 'profile-live-qualification-v1'
SCHEMA_EXTENSION = '''
CREATE TABLE live_profile_migration (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    legacy_inventory_sha256 TEXT NOT NULL,
    historical_sha256 TEXT NOT NULL,
    legacy_revision INTEGER NOT NULL,
    legacy_limits TEXT NOT NULL,
    legacy_profiles TEXT NOT NULL
);
CREATE TABLE live_profile_approval (
    approval_id TEXT PRIMARY KEY,
    grant_identity TEXT NOT NULL UNIQUE,
    request_id TEXT NOT NULL UNIQUE,
    grant_json TEXT NOT NULL,
    armed_utc INTEGER
);
CREATE TABLE live_profile_request (
    request_id TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL UNIQUE,
    binding_json TEXT NOT NULL
);
PRAGMA user_version=6;
'''


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def schema_rows(db):
    return [tuple(r) for r in db.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name')]


def snapshot_rows(db, tables):
    return {t: sorted((list(r) for r in db.execute('SELECT * FROM "' + t + '"')), key=repr) for t in tables}


FRESH_INVENTORY = digest({'origin': 'fresh_installation'})


def historical_digest(db, *, fresh=False):
    req = [list(r) for r in db.execute('SELECT * FROM requests WHERE request_id=?', (QUALIFICATION_RID,))]
    bind = [list(r) for r in db.execute('SELECT * FROM live_binding WHERE request_id=?', (QUALIFICATION_RID,))]
    if fresh:
        require(not req and not bind, 'historical_inventory_changed')
        return digest({'request': [], 'binding': [], 'price': []})
    price = [list(r) for r in db.execute('SELECT * FROM price_versions WHERE version=?',
             (json.loads(db.execute('SELECT rates FROM requests WHERE request_id=?', (QUALIFICATION_RID,)).fetchone()[0])['version'],))]
    require(len(req)==len(bind)==len(price)==1, 'historical_inventory_changed')
    return digest({'request':req,'binding':bind,'price':price})


@dataclass(frozen=True)
class QualificationGrant:
    approval_id: str
    actor: int
    account: int
    mode: str
    collection: str
    binding: ep.CountBinding
    profile_digest: str
    max_cost_micro: int
    max_tokens: int
    expires_utc: int
    review_digest: str

    def validate(self):
        opaque_id(self.approval_id); account_id(self.actor); account_id(self.account)
        require(type(self.binding) is ep.CountBinding, 'invalid_live_approval')
        opaque_id(self.binding.request_id)
        require(self.approval_id != self.binding.request_id and
                QUALIFICATION_RID not in (self.approval_id,self.binding.request_id) and
                self.mode in MODES and self.collection == 'synthetic-a' and
                all(ep._hex(v) for v in (self.binding.profile_identity,self.binding.request_sha256,
                    self.binding.count_sha256,self.binding.evidence_sha256,self.binding.citations_sha256,
                    self.profile_digest,self.review_digest)) and
                type(self.max_cost_micro) is int and 0 < self.max_cost_micro <= 1_000_000 and
                type(self.max_tokens) is int and 0 < self.max_tokens <= adapter.MAX_INPUT+adapter.MAX_OUTPUT and
                type(self.expires_utc) is int and 0 < self.expires_utc < 2**53, 'invalid_live_approval')

    @property
    def identity(self):
        self.validate()
        return digest({'contract':CONTRACT, **asdict(self)})

    @classmethod
    def from_json(cls, raw):
        v=json.loads(raw)
        g=cls(**{**v,'binding':ep.CountBinding(**v['binding'])})
        g.validate()
        require(canonical(asdict(g))==raw,'invalid_live_approval')
        return g


class _QualificationLedger(_LiveLedger):
    SCHEMA_VERSION=6
    SCHEMA_SQL=_LiveLedger.SCHEMA_SQL.replace('PRAGMA user_version=4;',SCHEMA_EXTENSION)

    def _ordinary_inventory(self, db):
        # Schema 6 has only qualification requests. The ordinary successor
        # validates its own additional records without weakening these checks.
        return set(), {}

    def configure_profiles(self,*_): raise Refused('use_configured_research')
    def resume_profiles(self,*_): raise Refused('use_configured_research')


    @staticmethod
    def _quiet(db,row):
        require(row['paused'] == 1 and not row['fault'],'paused_fault_free_required')
        require(db.execute("SELECT 1 FROM requests WHERE status IN ('reserved','dispatched','uncertain') LIMIT 1").fetchone() is None,
                'outstanding_live_request')

    @staticmethod
    def _approval(db,grant,*,armed=False):
        row=db.execute('SELECT * FROM live_profile_approval WHERE approval_id=?',(grant.approval_id,)).fetchone()
        require(row is not None and row['grant_identity']==grant.identity and row['request_id']==grant.binding.request_id and
                row['grant_json']==canonical(asdict(grant)) and (not armed or type(row['armed_utc']) is int),
                'live_approval_not_staged')
        return row

    def _verify_binding_inventory(self,db):
        super()._verify_binding_inventory(db)
        try:
            with closing(sqlite3.connect(':memory:')) as expected:
                expected.executescript(self.SCHEMA_SQL)
                require(self._matches_schema(db, expected),'successor_schema_changed')
            m=db.execute('SELECT * FROM live_profile_migration').fetchall()
            require(len(m)==1 and m[0]['singleton']==1 and ep._hex(m[0]['legacy_inventory_sha256']) and
                    m[0]['historical_sha256']==historical_digest(db, fresh=m[0]['legacy_inventory_sha256']==FRESH_INVENTORY),'historical_inventory_changed')
            Limits.decode(m[0]['legacy_limits'])
            original=json.loads(m[0]['legacy_profiles'])
            require(set(original)==set(MODES),'legacy_configuration_changed')
            approvals={}
            for r in db.execute('SELECT * FROM live_profile_approval'):
                g=QualificationGrant.from_json(r['grant_json'])
                require(g.approval_id==r['approval_id'] and g.identity==r['grant_identity'] and
                        g.binding.request_id==r['request_id'] and (r['armed_utc'] is None or
                        (type(r['armed_utc']) is int and 0<r['armed_utc']<g.expires_utc)), 'approval_inventory_changed')
                approvals[g.approval_id]=g
            seen=set()
            for r in db.execute('SELECT p.*,r.mode,r.account,b.body_digest,b.count_digest,b.profile_digest '
                'FROM live_profile_request p JOIN requests r USING(request_id) JOIN live_binding b USING(request_id)'):
                g=approvals[r['approval_id']];b=g.binding
                require(r['request_id']==b.request_id and r['mode']==g.mode and r['account']==g.account and
                        r['body_digest']==b.request_sha256 and r['count_digest']==b.count_sha256 and
                        r['profile_digest']==g.profile_digest and r['binding_json']==canonical({'contract':CONTRACT,
                            'grant_identity':g.identity,'count_binding':asdict(b)}) and
                        self._approval(db,g,armed=True) is not None,'live_request_inventory_changed')
                seen.add(r['request_id'])
            ordinary, ordinary_profiles = self._ordinary_inventory(db)
            require(not seen.intersection(ordinary) and
                    seen | ordinary == {r[0] for r in db.execute('SELECT request_id FROM requests WHERE request_id!=?',(QUALIFICATION_RID,))} and
                    seen=={r[0] for r in db.execute('SELECT request_id FROM live_profile_request')},'live_request_inventory_changed')
            control=db.execute('SELECT * FROM control WHERE singleton=1').fetchone()
            profiles=self._profiles(db)
            if not approvals and not ordinary_profiles:
                # Preserve the exact legacy staged settings, but no real grant
                # exists and the successor's raw/legacy execution APIs refuse.
                require(control['revision']==m[0]['legacy_revision'] and control['limits']==m[0]['legacy_limits'] and
                        canonical(profiles)==canonical(original) and control['paused']==1,'legacy_stage_changed')
            else:
                ids={g.identity:g.mode for g in approvals.values()}
                require(not set(ids).intersection(ordinary_profiles), 'profile_identity_collision')
                ids.update(ordinary_profiles)
                require(sum(x is not None for x in profiles.values())==1 and
                        all(x is None or (x in ids and ids[x]==mode) for mode,x in profiles.items()),'live_stage_changed')
        except Exception:
            raise LedgerUnavailable('live qualification inventory invalid') from None

    def _matches_schema(self, db, expected):
        return schema_rows(db) == schema_rows(expected)


    def _settlement_fault(self,prepared,meter,association):
        return 'provider_count_mismatch' if prepared.estimated_input is None and meter.units.input_tokens!=prepared.bound.input_tokens else None


class ProfileProviderOwner(LiveOwner):
    """Shared reservation, provider dispatch and settlement for configured research."""
    _ledger_type=_QualificationLedger

    def __init__(self,directory,*,clock=None,managed=False,owner_fd=None):
        super().__init__(directory,adapter.DraftConfig(None,None),None,clock=clock,managed=managed,owner_fd=owner_fd)

    def configure(self,*a,**kw): raise Refused('use_configured_research')
    def resume(self,*a,**kw): raise Refused('use_configured_research')
    def execute(self,*a,**kw): raise Refused('use_configured_research')

    def _provider(self):
        self._check_owner()
        state = models.load(self.directory)
        return state, credential_revision(self.directory, models.answer_connection(state))


    def _execute_reserved(self,intent,session,assoc,*,check_activation=None,project=None):
        bound=assoc.bound;rid=bound.request_id;authority=assoc.authority
        def fresh(phase):
            self._check_owner();session.read_current(bound.plan.mode,phase)
            require(session.authorize(session.target,phase)==authority,'authorization_changed')
            if check_activation is not None:
                check_activation()
        try:
            fresh('before_count')
            self._ledger.check_count(rid,bound.draft,authority,bound.count_bytes,association=assoc,project=project)
            cred=wire.answer_credential(self.directory, bound.plan, project)
            transport=wire.ProfileHTTPS(bound,intent.question,intent.evidence,cred)
            session.count_window()
            observed,status,body=transport.count(bound)
            counted=ep.bind_count(bound,observed_binding=observed,status=status,body=body)
            assoc=replace(assoc,counted=counted)
        except wire.ProviderNotReached:return self._cancel(rid,'provider_unavailable')
        except Refused as exc:return self._cancel(rid,exc.reason)
        except Exception:return self._cancel(rid,'input_count_unavailable')
        try:
            fresh('before_claim')
            self._ledger.claim_bound(rid,counted.prepared,authority,bound.count_bytes,association=assoc,project=project)
        except Refused as exc:return self._cancel(rid,exc.reason)
        except Exception:return self._unknown(rid)
        try:
            # Keep the claim on late dispatch-window or credential failures.
            # Only the transport's explicit pre-POST outcome releases it here.
            self._check_owner()
            require(wire.answer_credential(self.directory, bound.plan, project)==cred,'credential_changed')
            session.dispatch_window()
            try:
                status,body=transport.generate(bound,counted)
            except wire.ProviderNotReached:
                self._check_owner()
                self._ledger.cancel_untransmitted(rid)
                return ExecutionResult(rid,'refused','provider_unavailable')
            self._check_owner();review=ep.review_answer(bound,counted.prepared,status,body)
            if review.usage is None:
                self._unknown(rid,getattr(review,'response_id',None))
                return ExecutionResult(rid,'unconfirmed',review.reason)
            result=self._ledger.settle_bound(rid,counted.prepared,review.usage,association=assoc)
            if result!='settled' or review.reconcile:
                return ExecutionResult(rid,'reconcile',review.reason if result=='overrun' else result,review.usage)
        except Exception:return self._unknown(rid)
        try:fresh('before_disclosure');session.disclosure_window()
        except Exception:return ExecutionResult(rid,'withheld','authorization_changed',review.usage)
        if review.answer is None:return ExecutionResult(rid,'withheld',review.reason,review.usage)
        return ExecutionResult(rid,'settled',review.reason,review.usage,review.answer,bound.draft.citations)
