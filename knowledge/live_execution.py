"""M3E.2B.1: offline-only execution owner for future live accounting.

No network client, API endpoint, environment switch, or runnable service. The
caller supplies a trusted fake transport and current authorization callback.
The real WP/knowledge authority and OpenAI transport are not implemented here.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import threading

import openai_adapter as adapter
from provider_connections import DEFAULT
from quota_admin import ManagedLedger, Subject, Administrator, _admin
from usage_ledger import (Limits, Units, Rates, Refused, LedgerUnavailable,
                          canonical, opaque_id, mode_id)

STATE_NAME = 'live.sqlite'
LOCK_NAME = 'owner.lock'
QUALIFICATION_RID = 'ad08a20ba26f4f81acc87ad68ea5c087'
COUNT_PATH = DEFAULT.count_path
GENERATE_PATH = DEFAULT.generate_path
# Exact reviewed creation fields; count accepts the model-input-affecting subset.
CREATE_FIELDS = frozenset(('model', 'input', 'store', 'background', 'stream',
    'service_tier', 'tools', 'tool_choice', 'prompt_cache_options', 'truncation',
    'reasoning', 'max_output_tokens', 'text'))
COUNT_FIELDS = frozenset(('model', 'input', 'tools', 'tool_choice', 'truncation',
                          'reasoning', 'text'))
HEX = re.compile(r'[0-9a-f]{64}\Z')
KEY = re.compile(rb'sk-[A-Za-z0-9_-]{16,512}\Z')


def digest(value):
    return sha256(adapter.canonical(value)).hexdigest()


def private_dir(path):
    path = Path(path).absolute()
    try:
        s = path.lstat()
        if not stat.S_ISDIR(s.st_mode) or stat.S_IMODE(s.st_mode) != 0o700 or s.st_uid != os.geteuid():
            raise OSError('unsafe directory')
    except OSError:
        raise LedgerUnavailable('unsafe private directory') from None
    return path


def check_private(s, *, writable=True):
    if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1
        or stat.S_IMODE(s.st_mode) not in ((0o600,) if writable else (0o400, 0o600))):
        raise LedgerUnavailable('unsafe private file')


@dataclass(frozen=True, repr=False)
class ProviderSecret:
    value: str = field(repr=False)

    def __repr__(self):
        return 'ProviderSecret(<redacted>)'


def read_provider_secret(directory, connection=DEFAULT):
    """Future credential-file contract, NOT used by the offline owner.

    Only a fixed basename in a private directory; never reads an environment
    variable, URL, WP option or CLI argument containing a key. No network.
    """
    directory = private_dir(directory)
    fd = None
    try:
        fd = os.open(directory / connection.key_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        info = os.fstat(fd)
        check_private(info, writable=False)
        if not 19 <= info.st_size <= 516:
            raise LedgerUnavailable('invalid provider credential')
        raw = os.read(fd, 1024)
        if len(raw) != info.st_size:
            raise LedgerUnavailable('invalid provider credential')
        if raw.endswith(b'\n'):
            raw = raw[:-1]
        if not connection.key_pattern.fullmatch(raw):
            raise LedgerUnavailable('invalid provider credential')
        return ProviderSecret(raw.decode('ascii'))
    except OSError:
        raise LedgerUnavailable('provider credential unavailable') from None
    finally:
        if fd is not None:
            os.close(fd)


@dataclass(frozen=True)
class Target:
    mode: str
    collection: str
    evidence_digest: str
    request_digest: str


@dataclass(frozen=True)
class Authority:
    """Fresh server-derived grant, not a credential or browser claim.

    Callback must reread approved-account, pilot, roles, collection, context,
    and catalogue authority on EVERY invocation, not cache this object.
    """
    subject: Subject
    target: Target
    revision: str

    def validate(self, target):
        if type(self.subject) is not Subject:
            raise Refused('unauthorized')
        self.subject.validate()
        if (self.target != target or target.mode not in self.subject.modes
            or type(self.revision) is not str or not HEX.fullmatch(self.revision)):
            raise Refused('unauthorized')


@dataclass(frozen=True)
class ExecutionResult:
    request_id: str
    status: str
    reason: str
    # No raw request/response envelope or credential; answer is transient.
    meter: adapter.Meter | None = None
    answer: adapter.Answer | None = field(default=None, repr=False)
    citations: tuple[adapter.CitationBinding, ...] = ()


def count_body(draft):
    raw = adapter.decode(draft.body, adapter.MAX_BODY)
    if (type(raw) is not dict or set(raw) != CREATE_FIELDS
        or raw['model'] != draft.profile.model
        or raw['max_output_tokens'] != draft.profile.max_output_tokens
        or raw['store'] is not False or raw['background'] is not False or raw['stream'] is not False
        or raw['service_tier'] != 'default' or raw['tools'] != [] or raw['tool_choice'] != 'none'
        or raw['prompt_cache_options'] != {'mode': 'explicit'} or raw['truncation'] != 'disabled'):
        raise Refused('unreviewed_request_contract')
    return adapter.canonical({k: raw[k] for k in COUNT_FIELDS})


def prepare_count(draft, status, body):
    if type(status) is not int or status != 200:
        raise Refused('input_count_unavailable')
    try:
        data = adapter.decode(body, 4096)
        adapter.fields(data, ('object', 'input_tokens'), reason='invalid_count_response')
        adapter.require(data['object'] == 'response.input_tokens', 'invalid_count_response')
        return adapter.qualify_input(draft, request_sha256=draft.sha256, input_tokens=data['input_tokens'])
    except adapter.AdapterError as exc:
        if exc.reason == 'input_count_out_of_bounds' and type(data['input_tokens']) is int and data['input_tokens'] > draft.profile.max_input_tokens:
            raise Refused('evidence_limit') from None
        raise Refused('input_count_unavailable') from None
    except (TypeError, ValueError, RecursionError):
        raise Refused('input_count_unavailable') from None


class _LiveLedger(ManagedLedger):
    # Separate schema. A simulation or legacy ledger cannot open here or vice versa.
    SCHEMA_VERSION = 4
    SCHEMA_SQL = ManagedLedger.SCHEMA_SQL.replace('PRAGMA user_version=2;', '''
CREATE TABLE live_configuration (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    profiles TEXT NOT NULL
);
INSERT INTO live_configuration VALUES(1,'{"advanced":null,"standard":null}');
CREATE TABLE live_binding (
    request_id TEXT PRIMARY KEY,
    body_digest TEXT NOT NULL,
    count_digest TEXT NOT NULL,
    profile_digest TEXT NOT NULL,
    authority_digest TEXT NOT NULL,
    model TEXT NOT NULL,
    counted_input INTEGER,
    response_id TEXT UNIQUE
);
PRAGMA user_version=4;
''')

    def _check_file(self):
        private_dir(self.path.parent)
        try:
            check_private(self.path.lstat())
        except OSError:
            raise LedgerUnavailable('live ledger unavailable') from None

    # The existing raw APIs are not the live dispatch contract.
    def reserve(self, *_a, **_k): raise Refused('use_bound_execution')
    def claim_dispatch(self, *_a, **_k): raise Refused('use_bound_execution')
    def reserve_for(self, *_a, **_k): raise Refused('use_bound_execution')
    def claim_for(self, *_a, **_k): raise Refused('use_bound_execution')
    def settle(self, *_a, **_k): raise Refused('use_bound_execution')
    def acknowledge_fault(self): raise Refused('live_reconciliation_not_installed')
    def configure(self, *_a, **_k): raise Refused('use_bound_configuration')
    def resume(self): raise Refused('use_bound_configuration')
    def recover_quiescent_dispatches(self): raise Refused('use_exclusive_owner_recovery')

    @staticmethod
    def _profiles(db):
        row=db.execute('SELECT profiles FROM live_configuration WHERE singleton=1').fetchone()
        try:
            profiles=json.loads(row[0])
            if type(profiles) is not dict or set(profiles)!={'standard','advanced'} or not all(v is None or (type(v) is str and HEX.fullmatch(v)) for v in profiles.values()):raise ValueError('profile')
        except (TypeError,ValueError,KeyError,IndexError):
            raise LedgerUnavailable('invalid saved live profiles') from None
        return profiles

    @classmethod
    def _profile_key(cls, profile, association=None):
        if association is not None:raise Refused('unsupported_profile_association')
        return digest(asdict(profile))

    @classmethod
    def _match_profile(cls,db,limits,mode,profile,association=None):
        if limits.rate(mode) is None:
            raise Refused('mode_disabled')
        if limits.rate(mode)!=profile.rates or cls._profiles(db)[mode]!=cls._profile_key(profile,association):
            raise Refused('live_profile_mismatch')

    def configure_profiles(self,config,limits):
        encoded=limits.encode()
        profiles={m:None if limits.rate(m) is None else digest(asdict(config.profile(m))) for m in ('standard','advanced')}
        with self._transaction() as db:
            self._state(db);self._profiles(db);self._register_rates(db,limits)
            db.execute('UPDATE control SET limits=?,revision=revision+1,paused=1 WHERE singleton=1',(encoded,))
            db.execute('UPDATE live_configuration SET profiles=? WHERE singleton=1',(canonical(profiles),))

    def resume_profiles(self,config):
        with self._transaction() as db:
            row,limits,_,_,month=self._state(db)
            if row['fault']:raise Refused('accounting_fault')
            if db.execute("SELECT 1 FROM requests WHERE status IN ('reserved','dispatched','uncertain') LIMIT 1").fetchone():
                raise Refused('outstanding_live_request')
            profiles=self._profiles(db);budget=self._budget(db,month);reasons=[]
            for mode in ('standard','advanced'):
                rates=limits.rate(mode)
                if rates is None:
                    if profiles[mode] is not None:raise LedgerUnavailable('disabled profile mismatch')
                    continue
                self._match_profile(db,limits,mode,config.profile(mode))
                if not self._resume_mode_eligible(db,mode):reasons.append('quota_disabled');continue
                try:self._global_check(row,limits,budget,mode,rates.cost(Units(1,1)),2,ignore_pause=True)
                except Refused as exc:reasons.append(exc.reason);continue
                reasons.append('eligible')
            if 'eligible' not in reasons:raise Refused(reasons[0] if reasons else 'mode_disabled')
            db.execute('UPDATE control SET paused=0 WHERE singleton=1')

    def _verify_binding_inventory(self, db):
        if db.execute('SELECT 1 FROM requests r LEFT JOIN live_binding b USING(request_id) WHERE b.request_id IS NULL LIMIT 1').fetchone() or db.execute('SELECT 1 FROM live_binding b LEFT JOIN requests r USING(request_id) WHERE r.request_id IS NULL LIMIT 1').fetchone():
            raise LedgerUnavailable('live binding inventory mismatch')

    @staticmethod
    def interrupted(db):
        return db.execute("SELECT 1 FROM requests WHERE status IN ('reserved','dispatched') LIMIT 1").fetchone() is not None

    def recover_owner(self):
        """Only under exclusive owner lock; never performed on simulator."""
        with self._transaction() as db:
            self._state(db);self._profiles(db)
            self._verify_binding_inventory(db)
            # No generation claim can have occurred for reserved-only work.
            # Both reviewed count endpoints are nonbillable. Generation
            # always requires the durable dispatch claim first.
            cancelled = db.execute("UPDATE requests SET status='cancelled' WHERE status='reserved'").rowcount
            held = db.execute("UPDATE requests SET status='uncertain' WHERE status='dispatched'").rowcount
            db.execute('UPDATE control SET paused=1 WHERE singleton=1')
            if held or db.execute("SELECT 1 FROM requests WHERE status='uncertain' LIMIT 1").fetchone():
                self._latch(db, 'uncertain_dispatch')
            return cancelled, held

    @staticmethod
    def _binding(draft, authority, count):
        # Hashes are for integrity/reconciliation, not anonymization. No prompt storage.
        return (draft.sha256, sha256(count).hexdigest(), digest(asdict(draft.profile)),
                digest(asdict(authority)), draft.profile.model)

    def _extra_binding(self, db, rid, draft, authority, count, association, *, insert=False, prepared=None):
        if association is not None:raise Refused('unsupported_profile_association')

    def _settlement_extra(self, db, rid, prepared, association):
        if association is not None:raise LedgerUnavailable('unsupported_profile_association')

    def _settlement_fault(self, prepared, meter, association):
        return None

    @classmethod
    def _authorize_spending(cls, db, month, limits, *, project=None):
        """An optional allocation policy on the shared accounting transaction."""

    @classmethod
    def _check_bound_spending(cls, db, month, rates, maximum, *, already_reserved=False):
        """Apply optional provider ceilings in the same transaction as the reservation."""

    def reserve_bound(self, rid, draft, authority, count, *, association=None, project=None):
        opaque_id(rid); mode_id(draft.mode)
        authority.validate(authority.target)
        if authority.target.mode!=draft.mode or authority.target.request_digest!=draft.sha256:raise Refused('request_binding_changed')
        subject = authority.subject; subject.validate()
        maximum = Units(draft.profile.max_input_tokens, draft.profile.max_output_tokens, 0)
        maximum.validate()
        expected = self._binding(draft, authority, count)
        with self._transaction() as db:
            row, limits, utc, day, month = self._state(db)
            if db.execute('SELECT 1 FROM requests WHERE request_id=?', (rid,)).fetchone():
                raise Refused('duplicate_request')
            if db.execute("SELECT 1 FROM requests WHERE status IN ('reserved','dispatched','uncertain') LIMIT 1").fetchone():
                raise Refused('outstanding_live_request')
            self._match_profile(db,limits,draft.mode,draft.profile,association)
            rates = limits.rate(draft.mode)
            cost = rates.cost(maximum)
            allowed = draft.mode in subject.modes
            allowance = self._effective_allowance(db, subject.account, draft.mode, allowed, subject)
            self._quota_check(allowed, allowance, self._quota(db, subject.account, draft.mode, day, month), 1)
            self._authorize_spending(db, month, limits, project=project)
            self._check_bound_spending(db, month, rates, cost)
            self._global_check(row, limits, self._budget(db, month), draft.mode, cost, maximum.tokens)
            db.execute('INSERT INTO requests(request_id,account,mode,admitted_utc,day,month,config_revision,rates,bound,max_cost,max_tokens,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,\'reserved\')',
                (rid,subject.account,draft.mode,utc,day,month,row['revision'],canonical(asdict(rates)),canonical(asdict(maximum)),cost,maximum.tokens))
            db.execute('INSERT INTO live_binding(request_id,body_digest,count_digest,profile_digest,authority_digest,model) VALUES(?,?,?,?,?,?)', (rid,*expected))
            self._extra_binding(db,rid,draft,authority,count,association,insert=True)

    def check_count(self, rid, draft, authority, count, *, association=None, project=None):
        with self._transaction() as db:
            row,limits,_,day,month=self._state(db); req=self._request(db,rid)
            binding=db.execute('SELECT body_digest,count_digest,profile_digest,authority_digest,model FROM live_binding WHERE request_id=?',(rid,)).fetchone()
            if binding is None or tuple(binding)!=self._binding(draft,authority,count) or req['account']!=authority.subject.account or req['mode']!=draft.mode:
                raise Refused('request_binding_changed')
            self._extra_binding(db,rid,draft,authority,count,association)
            if req['status']!='reserved' or req['config_revision']!=row['revision'] or req['day']!=day or req['month']!=month:
                raise Refused('stale_configuration')
            self._match_profile(db,limits,draft.mode,draft.profile,association)
            subject=authority.subject; allowed=draft.mode in subject.modes
            a=self._effective_allowance(db,subject.account,draft.mode,allowed,subject)
            self._quota_check(allowed,a,self._quota(db,subject.account,draft.mode,day,month),0)
            self._authorize_spending(db, month, limits, project=project)
            self._check_bound_spending(db, month, draft.profile.rates, 0, already_reserved=True)
            self._global_check(row,limits,self._budget(db,month),draft.mode,already_reserved=True)

    def claim_bound(self, rid, prepared, authority, count, *, association=None, project=None):
        draft=prepared.draft; subject=authority.subject
        expected=self._binding(draft,authority,count)
        with self._transaction() as db:
            row,limits,utc,day,month=self._state(db)
            req=self._request(db,rid)
            binding=db.execute('SELECT body_digest,count_digest,profile_digest,authority_digest,model FROM live_binding WHERE request_id=?',(rid,)).fetchone()
            if binding is None or tuple(binding)!=expected or req['account']!=subject.account or req['mode']!=draft.mode:
                raise Refused('request_binding_changed')
            self._extra_binding(db,rid,draft,authority,count,association,prepared=prepared)
            if req['status']!='reserved': raise Refused('not_reserved')
            if req['config_revision']!=row['revision']:
                raise Refused('stale_configuration')
            self._match_profile(db,limits,draft.mode,draft.profile,association)
            if req['day']!=day or req['month']!=month:
                raise Refused('accounting_period_changed')
            bound=prepared.bound; bound.validate(); rates=draft.profile.rates
            if bound.input_tokens<=0 or bound.output_tokens!=draft.profile.max_output_tokens or bound.tool_calls!=0 or not bound.within(Units(**json.loads(req['bound']))):
                raise Refused('input_bound_changed')
            allowed=draft.mode in subject.modes
            a=self._effective_allowance(db,subject.account,draft.mode,allowed,subject)
            self._quota_check(allowed,a,self._quota(db,subject.account,draft.mode,day,month),0)
            # Claim checks the original full-cap reservation; then atomically narrows it.
            self._authorize_spending(db, month, limits, project=project)
            self._check_bound_spending(db, month, draft.profile.rates, 0, already_reserved=True)
            self._global_check(row,limits,self._budget(db,month),draft.mode,already_reserved=True)
            db.execute("UPDATE requests SET status='dispatched',dispatched_utc=?,bound=?,max_cost=?,max_tokens=? WHERE request_id=?",(utc,canonical(asdict(bound)),rates.cost(bound),bound.tokens,rid))
            db.execute('UPDATE live_binding SET counted_input=? WHERE request_id=?',(prepared.estimated_input or bound.input_tokens,rid))

    def settle_bound(self, rid, prepared, meter, *, association=None):
        with self._transaction() as db:
            _,_,utc,_,month=self._state(db); req=self._request(db,rid)
            b=db.execute('SELECT * FROM live_binding WHERE request_id=?',(rid,)).fetchone()
            if (b is None or b['body_digest']!=prepared.draft.sha256 or b['profile_digest']!=digest(asdict(prepared.draft.profile))
                or req['status']!='dispatched' or b['response_id'] is not None
                or b['counted_input']!=(prepared.estimated_input or prepared.bound.input_tokens) or req['bound']!=canonical(asdict(prepared.bound))):
                raise LedgerUnavailable('settlement binding mismatch')
            self._settlement_extra(db,rid,prepared,association)
            rates=Rates(**json.loads(req['rates'])); actual=meter.units; actual.validate()
            if rates!=prepared.draft.profile.rates or meter.rate_version!=rates.version or meter.cost_micro!=rates.cost(actual):
                raise LedgerUnavailable('settlement rate mismatch')
            if db.execute('SELECT 1 FROM live_binding WHERE response_id=?',(meter.response_id,)).fetchone():
                raise LedgerUnavailable('duplicate provider response')
            db.execute("UPDATE requests SET status='settled',settled_utc=?,settled_month=?,actual=?,actual_cost=?,actual_tokens=? WHERE request_id=?",(utc,month,canonical(asdict(actual)),meter.cost_micro,actual.tokens,rid))
            db.execute('UPDATE live_binding SET response_id=? WHERE request_id=?',(meter.response_id,rid))
            if not actual.within(prepared.bound) or meter.cost_micro>req['max_cost']:
                self._latch(db,'provider_overrun')
                return 'overrun'
            fault=self._settlement_fault(prepared,meter,association)
            if fault:
                self._latch(db,fault)
                return fault
            return 'settled'

    def hold(self,rid, response_id=None):
        with self._transaction() as db:
            self._state(db)
            changed = db.execute("UPDATE requests SET status='uncertain' WHERE request_id=? AND status='dispatched'",(rid,))
            if changed.rowcount and response_id:
                db.execute('UPDATE live_binding SET response_id=? WHERE request_id=?',(response_id,rid))
            self._latch(db,'live_outcome_unconfirmed')

    def cancel_untransmitted(self, rid):
        """The one-shot transport proved its POST was never attempted."""
        with self._transaction() as db:
            self._state(db)
            if db.execute("UPDATE requests SET status='cancelled' WHERE request_id=? AND status='dispatched'",
                          (rid,)).rowcount != 1:
                raise LedgerUnavailable('dispatch_state_changed')


# Pass the existing open file description to any provider executor.
provider_owner_fd = ContextVar('provider_owner_fd', default=None)
provider_dispatch_deadline = ContextVar('provider_dispatch_deadline', default=None)
provider_termination_deadline = ContextVar('provider_termination_deadline', default=None)

class LiveOwner:
    """One process owner, at most one operation in flight globally.

    Local Linux filesystem only. No HTTP handler and no real transport supplied.
    Only the owner invokes the private ledger; another process must not mutate
    it outside this ownership protocol. This is not distributed locking.
    """
    _ledger_type = _LiveLedger

    def __init__(self, directory, config, transport, *, clock=None, provision=False, managed=False, owner_fd=None):
        if type(config) is not adapter.DraftConfig:
            raise Refused('invalid_config')
        self._config=config;self._transport=transport;self._mutex=threading.Lock();self._lifecycle=threading.Lock();self._pid=os.getpid();self._fd=None;self._broken=False
        self.directory=private_dir(directory)
        if provision and ((self.directory / STATE_NAME).exists() or (self.directory / STATE_NAME).is_symlink()):
            raise LedgerUnavailable('live ledger already exists')
        try:
            flags=os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC
            if provision: flags|=os.O_CREAT|os.O_EXCL
            if owner_fd is None:
                self._fd=os.open(self.directory/LOCK_NAME,flags,0o600)
            else:
                if not managed or provision:
                    raise LedgerUnavailable('invalid owner attachment')
                self._fd=os.dup(owner_fd)
                if not os.path.samestat(os.fstat(self._fd),(self.directory/LOCK_NAME).lstat()):
                    raise LedgerUnavailable('live owner changed')
            check_private(os.fstat(self._fd))
            fcntl.flock(self._fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            path=self.directory/STATE_NAME
            if provision:
                self._ledger=self._ledger_type.create(path,'America/Toronto',Limits(0,None,0,None,None),clock=clock)
            else:
                self._ledger=self._ledger_type(path,clock=clock)
            dbstat=path.lstat();self._db_identity=(dbstat.st_dev,dbstat.st_ino)
            if managed:
                self._ledger.allow_paused_maintenance = False
                # A managed execution attachment holds the same exclusive lock.
                # Interrupted work must be recovered explicitly by the operator.
                with self._ledger._transaction(read_only=True) as db:
                    self._ledger._verify_binding_inventory(db)
                    if self._ledger.interrupted(db):
                        raise Refused('recovery_required')
                self.recovered = None
            else:
                self.recovered=self._recover()
        except Exception as exc:
            if self._fd is not None:os.close(self._fd);self._fd=None
            if isinstance(exc,(Refused,LedgerUnavailable)):raise
            raise LedgerUnavailable('live owner unavailable') from None

    def _recover(self):
        return self._ledger.recover_owner()

    def __enter__(self):self._check_owner();return self
    def __exit__(self,*_):self.close()
    def _check_owner(self):
        if self._fd is None or self._pid!=os.getpid():raise LedgerUnavailable('live owner not held')
        # Detect accidental replacement of the lock inode before work.
        try:
            current=(self.directory/LOCK_NAME).lstat();held=os.fstat(self._fd)
            check_private(current);check_private(held)
            if (current.st_dev,current.st_ino)!=(held.st_dev,held.st_ino):raise OSError('owner changed')
            dbstat=(self.directory/STATE_NAME).lstat();check_private(dbstat)
            if (dbstat.st_dev,dbstat.st_ino)!=self._db_identity:raise OSError('ledger changed')
        except OSError:raise LedgerUnavailable('live owner changed') from None

    @contextmanager
    def _operation(self):
        self._check_owner()
        if not self._mutex.acquire(blocking=False):raise Refused('live_busy')
        token = provider_owner_fd.set(self._fd)
        try:
            self._check_owner()
            yield
        finally:
            provider_owner_fd.reset(token)
            self._mutex.release()

    def close(self):
        if self._pid!=os.getpid():raise LedgerUnavailable('live owner not held')
        with self._mutex, self._lifecycle:
            if self._fd is not None:os.close(self._fd);self._fd=None

    def summary(self, admin):
        _admin(admin)
        with self._operation():return self._ledger.admin_summary(admin)

    def configure(self,admin,*,dollars_micro,tokens,advanced_reserve_micro,standard_enabled,advanced_enabled):
        _admin(admin)
        if type(standard_enabled) is not bool or type(advanced_enabled) is not bool:raise Refused('invalid_mode_setting')
        limits=Limits(dollars_micro,tokens,advanced_reserve_micro,
                      self._config.profile('standard').rates if standard_enabled else None,
                      self._config.profile('advanced').rates if advanced_enabled else None)
        with self._operation():
            self._ledger.configure_profiles(self._config,limits)

    def resume(self,admin):
        _admin(admin)
        with self._operation():
            if self._broken:raise LedgerUnavailable('live owner fault')
            self._ledger.resume_profiles(self._config)

    def pause(self,admin):
        _admin(admin)
        # May stop new claims while counting or during an in-flight generation.
        with self._lifecycle:
            self._check_owner();self._ledger.admin_pause(admin)

    @staticmethod
    def _authority(callback,target,phase):
        try:
            a=callback(target,phase)
            if type(a) is not Authority:raise Refused('unauthorized')
            a.validate(target);return a
        except Exception:raise Refused('unauthorized') from None

    def _unknown(self,rid,response_id=None):
        self._broken=True
        try:
            self._check_owner()
            if response_id:
                try:
                    self._ledger.hold(rid,response_id)
                except LedgerUnavailable:
                    self._ledger.hold(rid)  # A duplicate ID must not prevent a hold.
            else:
                self._ledger.hold(rid)
        except Exception:pass
        return ExecutionResult(rid,'unconfirmed','live_outcome_unconfirmed')

    def _cancel(self,rid,reason):
        try:self._check_owner();self._ledger.cancel_unstarted(rid)
        except Exception:return self._unknown(rid)
        return ExecutionResult(rid,'refused',reason)

    def execute(self,*,request_id,mode,question,evidence,authorize):
        """Execute with the injected, separately qualified transport.

        Reserve the full configured input/output cap before counting, then narrow
        at the one-shot generation claim. No replay, even after a lost response.
        """
        opaque_id(request_id);mode_id(mode)
        rid=request_id
        with self._operation():
            if self._broken:raise LedgerUnavailable('live owner fault')
            if type(evidence) is not dict:raise Refused('invalid_evidence')
            if evidence.get('status') in ('clarification_required','no_match'):
                # Free outcomes are handled by the already-authorized retrieval
                # caller. No external transport or accounting here.
                return ExecutionResult(rid,'free','no_generation_required')
            draft=adapter.build_request(self._config,mode,question,evidence)
            count=count_body(draft)
            target=Target(mode,evidence['collection'],digest(evidence),draft.sha256)
            authority=self._authority(authorize,target,'before_reserve')
            try:self._ledger.reserve_bound(rid,draft,authority,count)
            except Refused:raise
            except Exception:return self._unknown(rid)
            try:
                self._check_owner()
                if self._authority(authorize,target,'before_count')!=authority:raise Refused('authorization_changed')
                self._ledger.check_count(rid,draft,authority,count)
            except Refused as exc:return self._cancel(rid,exc.reason)
            except Exception:return self._unknown(rid)
            try:
                status,body=self._transport.count(count)
                prepared=prepare_count(draft,status,body)
            except Refused as exc:return self._cancel(rid,exc.reason)
            except Exception:return self._cancel(rid,'input_count_unavailable')
            try:
                self._check_owner()
                fresh=self._authority(authorize,target,'before_claim')
                if fresh!=authority:raise Refused('authorization_changed')
            except Refused as exc:return self._cancel(rid,exc.reason)
            except Exception:return self._unknown(rid)
            try:self._ledger.claim_bound(rid,prepared,fresh,count)
            except Refused as exc:return self._cancel(rid,exc.reason)
            except Exception:return self._unknown(rid)
            try:
                self._check_owner()
                status,body=self._transport.generate(draft.body)
                self._check_owner()
                review=adapter.read_response(prepared,status,body)
                if review.usage is None:
                    unknown=self._unknown(rid)
                    return ExecutionResult(rid,unknown.status,review.reason)
                result=self._ledger.settle_bound(rid,prepared,review.usage)
                if result=='overrun' or review.reconcile:
                    return ExecutionResult(rid,'reconcile',review.reason,review.usage)
            except Exception:return self._unknown(rid)
            # A changed grant suppresses disclosure, not the settled obligation.
            try:current=self._authority(authorize,target,'before_disclosure')
            except Refused:current=None
            if current!=authority:return ExecutionResult(rid,'withheld','authorization_changed',review.usage)
            if review.answer is None:return ExecutionResult(rid,'withheld',review.reason,review.usage)
            return ExecutionResult(rid,'settled',review.reason,review.usage,review.answer,draft.citations)
