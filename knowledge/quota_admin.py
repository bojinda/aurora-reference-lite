"""Trusted quota management boundary; no network or WordPress adapter yet.

The authenticated host must derive Subject/Administrator from fresh identity,
mode, pilot and collection checks. These dataclasses are NOT credentials.
ManagedLedger is a new explicitly provisioned schema; plain UsageLedger refuses
it. Policy resolution, request reservation, dispatch and readback share one
SQLite transaction. Never expose raw ledger methods as public endpoints.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
import json
import re
from usage_ledger import (UsageLedger, Allowance, Limits, Units, Refused,
                          LedgerUnavailable, MODES, MAX_ID, account_id,
                          mode_id, integer, canonical, opaque_id)

ROLE = re.compile(r'[a-zA-Z0-9_-]{1,128}\Z')
ZERO = Allowance(0, 0)

@dataclass(frozen=True)
class Subject:
    account: int
    roles: tuple[str, ...]
    modes: tuple[str, ...]  # independently authorized by the trusted host

    @property
    def guest(self):
        return self.roles == ('guest',)

    def validate(self):
        if self.guest:
            integer(self.account, -(2**60), -1, 'guest_account')
            if self.modes != ('standard',):
                raise Refused('invalid_modes')
        else:
            account_id(self.account)
        if (type(self.roles) is not tuple or len(self.roles)>64 or
            any(type(r) is not str or not ROLE.fullmatch(r) for r in self.roles) or
            len(set(self.roles))!=len(self.roles)):
            raise Refused('invalid_roles')
        if (type(self.modes) is not tuple or any(m not in MODES for m in self.modes)
            or len(set(self.modes))!=len(self.modes)):
            raise Refused('invalid_modes')

@dataclass(frozen=True)
class Administrator:
    account: int
    may_manage: bool

    def require(self):
        account_id(self.account)
        if self.may_manage is not True:
            raise Refused('management_forbidden')


def allowance(raw):
    if type(raw) is not dict or set(raw)!= {'daily','monthly'}:
        raise Refused('invalid_allowance')
    a=Allowance(**raw); a.validate(); return a


def within(a, ceiling):
    return a.monthly<=ceiling.monthly and (ceiling.daily is None or
            (a.daily is not None and a.daily<=ceiling.daily))


def validate_policy(p):
    if type(p) is not dict or set(p) not in ({'ceilings','roles','overrides'}, {'standard_default','roles','overrides'}):
        raise Refused('invalid_policy')
    r,o=(p[k] for k in ('roles','overrides'))
    if 'ceilings' in p:
        c = p['ceilings']
        if type(c) is not dict or set(c)!=set(MODES):
            raise Refused('invalid_ceilings')
        ceilings = {m:allowance(v) for m,v in c.items()}
    else:
        allowance(p['standard_default'])
        ceilings = {'advanced': ZERO}
    if type(r) is not dict or len(r)>128: raise Refused('invalid_role_policy')
    if type(o) is not dict or len(o)>10000: raise Refused('invalid_override_policy')
    for k,v in r.items():
        if type(k) is not str or not ROLE.fullmatch(k): raise Refused('invalid_role')
        if type(v) is not dict or set(v)!=set(MODES): raise Refused('invalid_role_policy')
    for k,v in o.items():
        if type(k) is not str or not re.fullmatch(r'[1-9][0-9]{0,18}',k): raise Refused('invalid_override_account')
        account_id(int(k))
        if type(v) is not dict or not v or not set(v)<=set(MODES): raise Refused('invalid_override_policy')
    for v in (*r.values(),*o.values()):
        for m,a in v.items():
            proposed = allowance(a)
            if m in ceilings and not within(proposed, ceilings[m]):
                raise Refused('allowance_above_ceiling')
    return p


def query_policy(raw):
    if type(raw) is not dict or set(raw) != {'daily_query_limit'}:
        raise Refused('invalid_policy')
    if raw['daily_query_limit'] is not None:
        integer(raw['daily_query_limit'], 1, 1_000_000, 'invalid_daily_limit')
    return raw


def resolve(p, subject, mode):
    validate_policy(p)
    if type(subject) is not Subject: raise Refused('invalid_subject')
    subject.validate(); mode_id(mode)
    if mode not in subject.modes: return ZERO
    matched=[allowance(p['roles'][r][mode]) for r in subject.roles if r in p['roles']]
    default = p.get('standard_default') if mode == 'standard' else None
    if (not matched and default is None) or any(a.monthly==0 or a.daily==0 for a in matched):
        return ZERO
    override = p['overrides'].get(str(subject.account), {}).get(mode)
    if override is not None:
        return allowance(override)
    if not matched:
        return allowance(default)
    daily=[a.daily for a in matched if a.daily is not None]
    return Allowance(min(daily) if daily else None,min(a.monthly for a in matched))


EMPTY = {'ceilings':{m:{'daily':0,'monthly':0} for m in MODES},'roles':{},'overrides':{}}

class ManagedLedger(UsageLedger):
    SCHEMA_VERSION=2
    SCHEMA_SQL=UsageLedger.SCHEMA_SQL.replace('PRAGMA user_version=1;', '''
CREATE TABLE quota_policy (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    revision INTEGER NOT NULL CHECK(revision>0),
    policy TEXT NOT NULL
);
CREATE TABLE quota_policy_audit (
    operation_id TEXT PRIMARY KEY,
    actor INTEGER NOT NULL,
    utc INTEGER NOT NULL,
    prior_revision INTEGER NOT NULL,
    new_revision INTEGER NOT NULL,
    proposed TEXT NOT NULL
);
PRAGMA user_version=2;
''') + '\nINSERT INTO quota_policy VALUES (1,1,\'' + canonical(EMPTY) + "');\n"

    @staticmethod
    def _policy(db):
        row=db.execute('SELECT revision,policy FROM quota_policy WHERE singleton=1').fetchone()
        if row is None: raise LedgerUnavailable('missing quota policy')
        try:
            p=json.loads(row['policy'])
            p=query_policy(p) if isinstance(p,dict) and 'daily_query_limit' in p else validate_policy(p)
            if type(row['revision']) is not int or row['revision']<1: raise ValueError('revision')
        except (TypeError, ValueError, KeyError) as exc:
            raise LedgerUnavailable('invalid saved quota policy') from exc
        return row['revision'],p

    def _effective_allowance(self, db, account, mode, authorized, subject):
        if type(subject) is not Subject: raise Refused('invalid_subject')
        subject.validate()
        if subject.account!=account: raise Refused('subject_mismatch')
        _,p=self._policy(db)
        return resolve(p,subject,mode) if authorized is True else ZERO

    def _resume_mode_eligible(self, db, mode):
        _,p=self._policy(db)
        configured = [v[mode] for v in p['roles'].values()]
        if mode == 'standard' and 'standard_default' in p:
            configured.extend([p['standard_default'], *(v[mode] for v in p['overrides'].values() if mode in v)])
        return any(v['monthly']>0 and v['daily']!=0 for v in configured)

    def admin_policy(self, admin):
        _admin(admin)
        with self._transaction() as db:
            self._state(db)
            rev,p=self._policy(db)
            return {'revision':rev,'policy':p}

    def admin_save_policy(self, admin, operation_id, expected_revision, policy):
        _admin(admin); opaque_id(operation_id)
        integer(expected_revision,1,MAX_ID,'policy_revision')
        encoded=canonical(validate_policy(policy))
        with self._transaction() as db:
            _,_,utc,*_=self._state(db)
            previous=db.execute('SELECT * FROM quota_policy_audit WHERE operation_id=?',(operation_id,)).fetchone()
            if previous:
                if (previous['actor'],previous['prior_revision'],previous['proposed'])==(admin.account,expected_revision,encoded):
                    return {'status':'already_saved','revision':previous['new_revision']}
                raise Refused('policy_operation_conflict')
            revision,old=self._policy(db)
            if revision!=expected_revision: raise Refused('stale_policy')
            new=revision+(canonical(old)!=encoded)
            if new!=revision:
                db.execute('UPDATE quota_policy SET revision=?,policy=? WHERE singleton=1',(new,encoded))
            db.execute('INSERT INTO quota_policy_audit VALUES(?,?,?,?,?,?)',(operation_id,admin.account,utc,revision,new,encoded))
            return {'status':'saved','revision':new}

    def reserve_for(self, request_id, subject, mode, bound):
        _subject(subject)
        return super().reserve(request_id,subject.account,mode,authorized=mode in subject.modes,allowance=subject,bound=bound)

    def claim_for(self, request_id, subject, mode):
        _subject(subject)
        return super().claim_dispatch(request_id,account=subject.account,mode=mode,authorized=mode in subject.modes,allowance=subject)

    def _summary_for(self, subject, mode):
        _subject(subject)
        return super().account_summary(subject.account,mode,authorized=mode in subject.modes,allowance=subject)

    def own_summary(self, subject):
        _subject(subject)
        return {m:self._summary_for(subject,m) for m in subject.modes}

    def admin_account(self, admin, target):
        _admin(admin); _subject(target)
        return {m:self._summary_for(target,m) for m in MODES}

    def admin_reset(self, admin, operation_id, target, modes, *, reset_daily=False):
        _admin(admin); _subject(target)
        return super().reset_allowance(operation_id,admin.account,target.account,modes,reset_daily=reset_daily)

    def admin_summary(self, admin):
        _admin(admin); return super().summary()

    def admin_pause(self, admin):
        _admin(admin); return super().pause()

    def admin_resume(self, admin):
        _admin(admin); return super().resume()

    def admin_limits(self, admin, limits):
        _admin(admin); return super().configure(limits)


def _subject(s):
    if type(s) is not Subject: raise Refused('invalid_subject')
    s.validate()


def _admin(a):
    if type(a) is not Administrator: raise Refused('management_forbidden')
    a.require()
