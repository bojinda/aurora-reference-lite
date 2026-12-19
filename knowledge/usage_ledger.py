"""Offline transactional admission ledger prototype (M3E.1A).

Trusted application/service code only. No HTTP API, user authentication, or
provider transport is implemented here. Values used for authority, request
bounds and settlements must be established by the executing service, never by
an untrusted browser. Integer money units are micro-USD (1 USD = 1,000,000).
SQLite is a local single-owner reference implementation, not a hosting mandate.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Callable, Iterator
from zoneinfo import ZoneInfo

MODES = ('standard', 'advanced')
ACTIVE = ('reserved', 'dispatched', 'uncertain')
MICRO = 1_000_000
MAX_MONEY = 10**12  # USD 1 million, explicit bounded prototype scope
MAX_TOKENS = 10**12
MAX_UNITS = 10**7
MAX_ID = 2**63 - 1
ID_RE = re.compile(r'[0-9a-f]{32}\Z')
RATE_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}\Z')


class LedgerUnavailable(RuntimeError):
    """Storage/clock/configuration failed. Never interpret as authorization."""


class Refused(ValueError):
    """Expected admission or management refusal; no dispatch authority."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def integer(value: int, low: int, high: int, field: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise Refused('invalid_' + field)
    return value


def opaque_id(value: str) -> str:
    if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
        raise Refused('invalid_operation_id')
    return value


def account_id(value: int) -> int:
    return integer(value, 1, MAX_ID, 'account')


def mode_id(mode: str) -> str:
    if mode not in MODES:
        raise Refused('invalid_mode')
    return mode


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False)


@dataclass(frozen=True)
class Units:
    input_tokens: int
    output_tokens: int  # includes reasoning
    tool_calls: int = 0

    def validate(self) -> None:
        integer(self.input_tokens, 0, MAX_UNITS, 'input_tokens')
        integer(self.output_tokens, 0, MAX_UNITS, 'output_tokens')
        integer(self.tool_calls, 0, 1000, 'tool_calls')

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def within(self, bound: Units) -> bool:
        return (self.input_tokens <= bound.input_tokens and self.output_tokens <= bound.output_tokens
                and self.tool_calls <= bound.tool_calls)


@dataclass(frozen=True, kw_only=True)
class MessageUsage(Units):
    """Measured total input includes the three disjoint cache buckets."""
    cache_read: int
    cache_write_5m: int
    cache_write_1h: int
    stop_reason: str
    refusal_category: str | None = None
    thinking_tokens: int | None = None

    def validate(self):
        super().validate()
        if not isinstance(self.stop_reason, str) or not re.fullmatch('[a-z_]{1,64}', self.stop_reason):
            raise Refused('invalid_stop_reason')
        if self.refusal_category is not None and (self.stop_reason != 'refusal' or
                not isinstance(self.refusal_category,str) or not re.fullmatch('[a-z_]{1,64}', self.refusal_category)):
            raise Refused('invalid_refusal_category')
        if self.thinking_tokens is not None:
            integer(self.thinking_tokens, 0, self.output_tokens, 'thinking_tokens')
        for n in (self.cache_read, self.cache_write_5m, self.cache_write_1h):
            integer(n, 0, self.input_tokens, 'cache_tokens')
        if self.cache_read+self.cache_write_5m+self.cache_write_1h > self.input_tokens or self.tool_calls:
            raise Refused('invalid_cache_usage')


@dataclass(frozen=True)
class Rates:
    version: str  # immutable price schedule identifier for this request
    input_per_million: int  # micro-USD
    output_per_million: int
    tool_per_call: int

    def validate(self) -> None:
        if not isinstance(self.version, str) or RATE_RE.fullmatch(self.version) is None:
            raise Refused('invalid_rate_version')
        from provider_connections import OLLAMA
        if self.version.startswith(OLLAMA.rate_prefix):
            for value in (self.input_per_million, self.output_per_million, self.tool_per_call):
                integer(value, 0, 0, 'local_rate')
            return
        integer(self.input_per_million, 1, MAX_MONEY, 'input_rate')
        integer(self.output_per_million, 1, MAX_MONEY, 'output_rate')
        integer(self.tool_per_call, 0, MAX_MONEY, 'tool_rate')

    def cost(self, units: Units) -> int:
        self.validate()
        units.validate()
        from provider_connections import rate_connection, MESSAGES
        if rate_connection(self.version).contract == MESSAGES:
            # Twentieths of an ordinary token. Reserve the highest supported
            # input rate until we have a measured TTL split. Round once.
            weight = 40 * units.input_tokens
            if isinstance(units, MessageUsage):
                weight = (20 * units.input_tokens - 18 * units.cache_read
                          + 5 * units.cache_write_5m + 20 * units.cache_write_1h)
            numerator = weight * self.input_per_million + 20 * units.output_tokens * self.output_per_million
            if isinstance(units, MessageUsage) and units.input_tokens > 100_000:
                # Haiku 5.5 charges the higher rate on every token of a long prompt.
                # The configured input cap is below this threshold. A measured overrun
                # must still settle at the actual tier and latch a fault.
                if self.version == 'anthropic-catalogue-1d1a78b0797f58108006521c78be825b139e8db070e0f385f58f8463c0221198':
                    numerator *= 5
            return integer((numerator + 20*MICRO - 1) // (20*MICRO), 0, MAX_MONEY, 'cost')
        if isinstance(units, MessageUsage):
            raise Refused('invalid_meter')
        numerator = units.input_tokens * self.input_per_million + units.output_tokens * self.output_per_million
        cost = (numerator + MICRO - 1) // MICRO + units.tool_calls * self.tool_per_call
        return integer(cost, 0, MAX_MONEY, 'cost')


@dataclass(frozen=True)
class Allowance:
    daily: int | None  # None = optional daily cap not configured
    monthly: int      # zero is disabled, never unlimited

    def validate(self) -> None:
        integer(self.monthly, 0, 1_000_000, 'monthly_allowance')
        if self.daily is not None:
            integer(self.daily, 0, 1_000_000, 'daily_allowance')


@dataclass(frozen=True)
class Limits:
    dollars_micro: int
    tokens: int | None
    advanced_reserve_micro: int
    standard: Rates | None  # None means disabled/unconfigured
    advanced: Rates | None

    def validate(self) -> None:
        integer(self.dollars_micro, 0, MAX_MONEY, 'dollar_limit')
        if self.tokens is not None:
            integer(self.tokens, 0, MAX_TOKENS, 'token_limit')
        integer(self.advanced_reserve_micro, 0, self.dollars_micro, 'advanced_reserve')
        for rates in (self.standard, self.advanced):
            if rates is not None:
                if type(rates) is not Rates:
                    raise Refused('invalid_rates')
                rates.validate()

    def rate(self, mode: str) -> Rates | None:
        return getattr(self, mode_id(mode))

    def encode(self) -> str:
        self.validate()
        return canonical(asdict(self))

    @classmethod
    def decode(cls, raw: str) -> Limits:
        try:
            obj = json.loads(raw)
            for key in MODES:
                if obj[key] is not None:
                    obj[key] = Rates(**obj[key])
            value = cls(**obj)
            value.validate()
            return value
        except (TypeError, ValueError, KeyError) as exc:
            raise LedgerUnavailable('invalid saved limits') from exc


SCHEMA = '''
CREATE TABLE control (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
    timezone TEXT NOT NULL,
    limits TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    paused INTEGER NOT NULL CHECK(paused IN (0,1)),
    fault TEXT NOT NULL,
    last_utc INTEGER NOT NULL
);
CREATE TABLE price_versions (
    version TEXT PRIMARY KEY,
    rates TEXT NOT NULL
);
CREATE TABLE requests (
    request_id TEXT PRIMARY KEY,
    account INTEGER NOT NULL CHECK(account>0),
    mode TEXT NOT NULL CHECK(mode IN ('standard','advanced')),
    admitted_utc INTEGER NOT NULL,
    day TEXT NOT NULL,
    month TEXT NOT NULL,
    config_revision INTEGER NOT NULL,
    rates TEXT NOT NULL,
    bound TEXT NOT NULL,
    max_cost INTEGER NOT NULL CHECK(max_cost>=0),
    max_tokens INTEGER NOT NULL CHECK(max_tokens>=0),
    status TEXT NOT NULL CHECK(status IN ('reserved','dispatched','uncertain','settled','cancelled')),
    dispatched_utc INTEGER,
    settled_utc INTEGER,
    settled_month TEXT,
    actual TEXT,
    actual_cost INTEGER,
    actual_tokens INTEGER
);
CREATE INDEX requests_account ON requests(account,mode,month,day,status);
CREATE INDEX requests_budget ON requests(status,settled_month,mode);
CREATE TABLE offsets (
    account INTEGER NOT NULL,
    mode TEXT NOT NULL,
    period_kind TEXT NOT NULL CHECK(period_kind IN ('month','day')),
    period TEXT NOT NULL,
    baseline INTEGER NOT NULL CHECK(baseline>=0),
    PRIMARY KEY(account,mode,period_kind,period)
);
CREATE TABLE reset_audit (
    operation_id TEXT PRIMARY KEY,
    actor INTEGER NOT NULL,
    account INTEGER NOT NULL,
    modes TEXT NOT NULL,
    reset_daily INTEGER NOT NULL CHECK(reset_daily IN(0,1)),
    utc INTEGER NOT NULL,
    changes TEXT NOT NULL
);
PRAGMA user_version=1;
'''


class UsageLedger:
    """One installation, one durable local ledger. Never serve directly to clients.

    All mutations/reads that participate in admission use BEGIN IMMEDIATE.
    The caller must own the executing service and recheck external permissions
    immediately before reserve AND dispatch. Dispatch claims are one-shot.
    No automatic retry or refund after an uncertain provider outcome.
    """

    SCHEMA_VERSION = 1
    SCHEMA_SQL = SCHEMA

    def _effective_allowance(self, db, account, mode, authorized, allowance):
        # Extension point for a trusted, transactional quota policy.
        # The base offline ledger retains the original explicit allowance API.
        return allowance

    def _resume_mode_eligible(self, db, mode):
        return True

    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None):
        self.path = Path(path).absolute()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._check_file()

    def _check_file(self):
        if self.path.is_symlink() or not self.path.is_file():
            raise LedgerUnavailable('ledger missing or unsafe')

    @classmethod
    def create(cls, path: Path, zone: str, limits: Limits, *, clock=None) -> UsageLedger:
        """Explicit provisioning only. Existing/missing ledgers never auto-reset."""
        limits.validate()
        try:
            ZoneInfo(zone)
        except Exception as exc:
            raise Refused('invalid_timezone') from exc
        path = Path(path).absolute()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        db = sqlite3.connect(path)
        try:
            with db:
                db.executescript('BEGIN IMMEDIATE;\n' + cls.SCHEMA_SQL)
                db.execute('INSERT INTO control VALUES (1,?,?,1,1,\'\',0)', (zone, limits.encode()))
                cls._register_rates(db, limits)
        finally:
            db.close()
        return cls(path, clock=clock)

    @contextmanager
    def _transaction(self, *, read_only=False) -> Iterator[sqlite3.Connection]:
        self._check_file()
        db = None
        try:
            db = sqlite3.connect(self.path.as_uri() + ('?mode=ro' if read_only else '?mode=rw'),
                                 uri=True, timeout=5, isolation_level=None)
            db.row_factory = sqlite3.Row
            if not read_only:
                db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN' if read_only else 'BEGIN IMMEDIATE')
            if db.execute('PRAGMA user_version').fetchone()[0] != self.SCHEMA_VERSION:
                raise LedgerUnavailable('unsupported ledger schema')
            yield db
            db.execute('COMMIT')
        except sqlite3.Error as exc:
            if db is not None and db.in_transaction:
                db.rollback()
            raise LedgerUnavailable('transaction failed') from exc
        except BaseException:
            if db is not None and db.in_transaction:
                db.rollback()
            raise
        finally:
            if db is not None:
                db.close()

    def _state(self, db, *, read_only=False):
        row = db.execute('SELECT * FROM control WHERE singleton=1').fetchone()
        if row is None:
            raise LedgerUnavailable('missing control row')
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise LedgerUnavailable('invalid server clock')
        utc = int(now.timestamp())
        if utc < row['last_utc']:
            raise LedgerUnavailable('server clock moved backwards')
        try:
            local = now.astimezone(ZoneInfo(row['timezone']))
        except Exception as exc:
            raise LedgerUnavailable('invalid saved timezone') from exc
        if not read_only:
            db.execute('UPDATE control SET last_utc=? WHERE singleton=1', (utc,))
        return row, Limits.decode(row['limits']), utc, local.date().isoformat(), local.strftime('%Y-%m')

    @staticmethod
    def _budget(db, month):
        # All open obligations survive cycle rollover. Late settlements are
        # conservatively accounted in the month in which they are settled.
        result = {k: 0 for k in ('settled_cost','settled_tokens','reserved_cost','reserved_tokens',
                                'uncertain_cost','uncertain_tokens','standard_cost','active_requests')}
        for row in db.execute("SELECT mode,status,max_cost,max_tokens,actual_cost,actual_tokens FROM requests "
                              "WHERE status IN ('reserved','dispatched','uncertain') OR "
                              "(status='settled' AND settled_month=?)", (month,)):
            if row['status'] == 'settled':
                prefix, cost, tokens = 'settled', row['actual_cost'], row['actual_tokens']
            elif row['status'] == 'uncertain':
                prefix, cost, tokens = 'uncertain', row['max_cost'], row['max_tokens']
                result['active_requests'] += 1
            else:
                prefix, cost, tokens = 'reserved', row['max_cost'], row['max_tokens']
                result['active_requests'] += 1
            if type(cost) is not int or type(tokens) is not int or cost < 0 or tokens < 0:
                raise LedgerUnavailable('invalid meter row')
            result[prefix+'_cost'] += cost
            result[prefix+'_tokens'] += tokens
            if row['mode'] == 'standard':
                result['standard_cost'] += cost
        result['used_cost'] = sum(result[k] for k in ('settled_cost','reserved_cost','uncertain_cost'))
        result['used_tokens'] = sum(result[k] for k in ('settled_tokens','reserved_tokens','uncertain_tokens'))
        return result

    @staticmethod
    def _completed(db, account, mode, kind, period):
        col = 'month' if kind == 'month' else 'day'
        return db.execute(f"SELECT count(*) FROM requests WHERE account=? AND mode=? AND {col}=? AND status='settled'",
                          (account, mode, period)).fetchone()[0]

    @classmethod
    def _quota(cls, db, account, mode, day, month):
        pending = db.execute("SELECT count(*) FROM requests WHERE account=? AND mode=? AND status IN ('reserved','dispatched','uncertain')",
                             (account, mode)).fetchone()[0]
        answer = {'pending': pending}
        for kind, period in (('month', month), ('day', day)):
            completed = cls._completed(db, account, mode, kind, period)
            row = db.execute('SELECT baseline FROM offsets WHERE account=? AND mode=? AND period_kind=? AND period=?',
                             (account,mode,kind,period)).fetchone()
            baseline = row[0] if row else 0
            if not 0 <= baseline <= completed:
                raise LedgerUnavailable('invalid quota reset baseline')
            answer[kind+'_used'] = completed - baseline + pending
            answer[kind+'_settled'] = completed
        return answer

    @staticmethod
    def _global_check(row, limits, budget, mode, cost=0, tokens=0, *, ignore_pause=False, already_reserved=False):
        if row['fault']:
            raise Refused('accounting_fault')
        if row['paused'] and not ignore_pause:
            raise Refused('paused')
        if limits.rate(mode) is None:
            raise Refused('mode_disabled')
        if limits.tokens == 0:
            raise Refused('token_limit')
        if limits.dollars_micro == 0:
            raise Refused('global_limit')
        # Equality is OK for an already reserved operation; it cannot enlarge
        # its allocation. New work must have positive cost/usage.
        if budget['used_cost'] + cost > limits.dollars_micro:
            raise Refused('dollar_limit')
        if limits.tokens is not None and budget['used_tokens'] + tokens > limits.tokens:
            raise Refused('token_limit')
        if mode == 'standard' and budget['standard_cost'] + cost > limits.dollars_micro - limits.advanced_reserve_micro:
            raise Refused('advanced_reserve')
        if not already_reserved and cost <= 0:
            raise Refused('invalid_cost_bound')

    @staticmethod
    def _quota_check(allowed, allowance, quota, additional):
        if allowed is not True:
            raise Refused('unauthorized')
        if type(allowance) is not Allowance:
            raise Refused('invalid_allowance')
        allowance.validate()
        if allowance.monthly == 0 or allowance.daily == 0:
            raise Refused('quota_disabled')
        if quota['month_used'] + additional > allowance.monthly:
            raise Refused('monthly_quota')
        if allowance.daily is not None and quota['day_used'] + additional > allowance.daily:
            raise Refused('daily_quota')

    @staticmethod
    def _register_rates(db, limits):
        for rates in (limits.standard, limits.advanced):
            if rates is None:
                continue
            encoded = canonical(asdict(rates))
            existing = db.execute('SELECT rates FROM price_versions WHERE version=?',(rates.version,)).fetchone()
            if existing is not None and existing[0] != encoded:
                raise Refused('price_version_conflict')
            if existing is None:
                db.execute('INSERT INTO price_versions VALUES (?,?)',(rates.version,encoded))

    def configure(self, limits: Limits) -> None:
        """Trusted admin only. Changed configuration requires deliberate resume."""
        encoded = limits.encode()
        with self._transaction() as db:
            row, _, *_ = self._state(db)
            if row['limits'] != encoded:
                self._register_rates(db, limits)
                db.execute('UPDATE control SET limits=?, revision=revision+1, paused=1 WHERE singleton=1', (encoded,))

    @staticmethod
    def _set_paused(db, *, advance_revision=False):
        updated = db.execute('UPDATE control SET paused=1, revision=revision+? WHERE singleton=1',
                             (int(advance_revision),))
        if updated.rowcount != 1:
            raise LedgerUnavailable('missing control row')

    def pause(self) -> None:
        with self._transaction() as db:
            self._state(db)
            self._set_paused(db)

    def resume(self) -> None:
        with self._transaction() as db:
            row, limits, _, _, month = self._state(db)
            budget = self._budget(db, month)
            if row['fault']:
                raise Refused('accounting_fault')
            # At least one enabled mode must have room for a minimal positive
            # paid request; actual admission still checks the real bound.
            reasons = []
            for mode in MODES:
                rates = limits.rate(mode)
                if rates is None:
                    continue
                if not self._resume_mode_eligible(db, mode):
                    reasons.append('quota_disabled')
                    continue
                try:
                    self._global_check(row, limits, budget, mode, rates.cost(Units(1,1)), 2, ignore_pause=True)
                except Refused as exc:
                    reasons.append(exc.reason)
                    continue
                db.execute('UPDATE control SET paused=0 WHERE singleton=1')
                return
            raise Refused(reasons[0] if reasons else 'mode_disabled')

    def reserve(self, request_id: str, account: int, mode: str, *, authorized: bool,
                allowance: Allowance, bound: Units) -> dict:
        """Reserve one logical query and maximum charges before any paid work."""
        opaque_id(request_id); account_id(account); mode_id(mode)
        if authorized is not True:
            raise Refused('unauthorized')
        if type(bound) is not Units:
            raise Refused('invalid_bound')
        bound.validate()
        if bound.input_tokens == 0 or bound.output_tokens == 0:
            raise Refused('invalid_bound')
        with self._transaction() as db:
            row, limits, utc, day, month = self._state(db)
            if db.execute('SELECT 1 FROM requests WHERE request_id=?',(request_id,)).fetchone():
                raise Refused('duplicate_request')
            rates = limits.rate(mode)
            if rates is None:
                raise Refused('mode_disabled')
            cost = rates.cost(bound)
            allowance = self._effective_allowance(db, account, mode, authorized, allowance)
            self._quota_check(authorized, allowance, self._quota(db, account, mode, day, month), 1)
            self._global_check(row, limits, self._budget(db, month), mode, cost, bound.tokens)
            db.execute('INSERT INTO requests(request_id,account,mode,admitted_utc,day,month,config_revision,rates,bound,max_cost,max_tokens,status) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?,?,\'reserved\')',
                       (request_id,account,mode,utc,day,month,row['revision'],canonical(asdict(rates)),canonical(asdict(bound)),cost,bound.tokens))
            return {'request_id':request_id,'reserved_cost':cost,'reserved_tokens':bound.tokens,'rate_version':rates.version}

    @staticmethod
    def _request(db, request_id):
        opaque_id(request_id)
        req = db.execute('SELECT * FROM requests WHERE request_id=?', (request_id,)).fetchone()
        if req is None:
            raise Refused('unknown_request')
        return req

    def claim_dispatch(self, request_id: str, *, account: int, mode: str, authorized: bool,
                       allowance: Allowance) -> dict:
        """One-shot dispatch authority. Recheck current entitlement immediately.

        Linearization point: work becomes in-flight when this transaction
        commits. A subsequent pause cannot retroactively cancel it. The caller
        must execute at most the single bounded operation claimed here.
        """
        account_id(account); mode_id(mode)
        if authorized is not True:
            raise Refused('unauthorized')
        with self._transaction() as db:
            row, limits, utc, day, month = self._state(db)
            req = self._request(db,request_id)
            if req['account'] != account or req['mode'] != mode:
                raise Refused('request_mismatch')
            if req['status'] != 'reserved':
                raise Refused('not_reserved')
            if req['config_revision'] != row['revision']:
                raise Refused('stale_configuration')
            allowance = self._effective_allowance(db, account, mode, authorized, allowance)
            self._quota_check(authorized, allowance, self._quota(db,account,mode,day,month),0)
            self._global_check(row,limits,self._budget(db,month),mode,already_reserved=True)
            db.execute("UPDATE requests SET status='dispatched',dispatched_utc=? WHERE request_id=?", (utc,request_id))
            return {'request_id':request_id,'bound':json.loads(req['bound']),'rates':json.loads(req['rates'])}

    def cancel_unstarted(self, request_id: str) -> None:
        """Positive evidence: no dispatch claim ever committed."""
        with self._transaction() as db:
            self._state(db)
            req = self._request(db,request_id)
            if req['status'] == 'cancelled':
                return
            if req['status'] != 'reserved':
                raise Refused('cannot_cancel_dispatched')
            db.execute("UPDATE requests SET status='cancelled' WHERE request_id=?", (request_id,))

    @staticmethod
    def _latch(db, reason):
        db.execute("UPDATE control SET paused=1,fault=CASE WHEN fault='' THEN ? ELSE fault END WHERE singleton=1", (reason,))

    def mark_uncertain(self, request_id: str) -> None:
        with self._transaction() as db:
            self._state(db)
            req = self._request(db,request_id)
            if req['status'] not in ('dispatched','uncertain'):
                raise Refused('not_dispatched')
            db.execute("UPDATE requests SET status='uncertain' WHERE request_id=?", (request_id,))
            self._latch(db,'uncertain_dispatch')

    def settle(self, request_id: str, actual: Units) -> str:
        """Record trusted provider usage with the reserved price version.

        Unknown/malformed usage retains the full reservation and latches a
        stop. A measured overrun records actual charges and also latches a stop.
        A repeated identical settlement is harmless. No automatic retries.
        """
        with self._transaction() as db:
            _, _, utc, _, month = self._state(db)
            req = self._request(db,request_id)
            if req['status'] not in ('dispatched','uncertain','settled'):
                raise Refused('not_dispatched')
            try:
                if type(actual) is not Units:
                    raise Refused('invalid_usage')
                actual.validate()
                rates = Rates(**json.loads(req['rates']))
                bound = Units(**json.loads(req['bound']))
                cost = rates.cost(actual)
                actual_json = canonical(asdict(actual))
            except (Refused, ValueError, TypeError, KeyError):
                if req['status'] != 'settled':
                    db.execute("UPDATE requests SET status='uncertain' WHERE request_id=?", (request_id,))
                self._latch(db,'invalid_settlement')
                return 'uncertain'
            if req['status'] == 'settled':
                if req['actual'] == actual_json and req['actual_cost'] == cost and req['actual_tokens'] == actual.tokens:
                    return 'already_settled'
                db.execute("UPDATE control SET paused=1,fault='conflicting_settlement' WHERE singleton=1")
                return 'conflict'
            db.execute("UPDATE requests SET status='settled',settled_utc=?,settled_month=?,actual=?,actual_cost=?,actual_tokens=? WHERE request_id=?",
                       (utc,month,actual_json,cost,actual.tokens,request_id))
            if not actual.within(bound) or cost > req['max_cost'] or actual.tokens > req['max_tokens']:
                self._latch(db,'provider_overrun')
                return 'overrun'
            return 'settled'

    def recover_quiescent_dispatches(self) -> int:
        """Trusted startup recovery, ONLY after proving all old workers stopped.

        A crash after claim cannot be distinguished from a charged request.
        Retain its bound, mark uncertain and latch the stop. Not a lease or a
        timeout-based retry mechanism. Reserved (unclaimed) work stays held.
        """
        with self._transaction() as db:
            self._state(db)
            count = db.execute("UPDATE requests SET status='uncertain' WHERE status='dispatched'").rowcount
            if count:
                self._latch(db,'uncertain_dispatch')
            return count

    def acknowledge_fault(self) -> None:
        """Explicit trusted operator review, not a refund or automatic resume."""
        with self._transaction() as db:
            row, _, *_ = self._state(db)
            if row['fault'] == 'conflicting_settlement':
                raise Refused('settlement_reconciliation_required')
            if db.execute("SELECT 1 FROM requests WHERE status IN ('uncertain','dispatched') LIMIT 1").fetchone():
                raise Refused('unresolved_dispatch')
            db.execute("UPDATE control SET fault='',paused=1 WHERE singleton=1")

    def reset_allowance(self, operation_id: str, actor: int, account: int, modes: tuple[str,...], *, reset_daily: bool=False) -> str:
        """Trusted administrator action. Offsets completed counts only; never
        deletes charges, counts, pending slots, or another account's allowance.
        The surrounding adapter must authenticate, authorize and CSRF-protect.
        """
        opaque_id(operation_id); account_id(actor); account_id(account)
        if type(modes) is not tuple or not modes or len(modes)>2 or any(m not in MODES for m in modes) or len(set(modes))!=len(modes):
            raise Refused('invalid_reset_modes')
        if type(reset_daily) is not bool:
            raise Refused('invalid_reset_daily')
        modes = tuple(sorted(modes)); encoded = canonical(modes)
        with self._transaction() as db:
            _, _, utc, day, month = self._state(db)
            previous = db.execute('SELECT * FROM reset_audit WHERE operation_id=?',(operation_id,)).fetchone()
            if previous:
                if (previous['actor'],previous['account'],previous['modes'],previous['reset_daily']) == (actor,account,encoded,int(reset_daily)):
                    return 'already_reset'
                raise Refused('reset_id_conflict')
            changes=[]
            for mode in modes:
                for kind, period in [('month',month)] + ([('day',day)] if reset_daily else []):
                    prior = db.execute('SELECT baseline FROM offsets WHERE account=? AND mode=? AND period_kind=? AND period=?', (account,mode,kind,period)).fetchone()
                    new = self._completed(db,account,mode,kind,period)
                    old = prior[0] if prior else 0
                    if not 0 <= old <= new:
                        raise LedgerUnavailable('invalid reset baseline')
                    db.execute('INSERT INTO offsets VALUES(?,?,?,?,?) ON CONFLICT(account,mode,period_kind,period) DO UPDATE SET baseline=excluded.baseline',
                               (account,mode,kind,period,new))
                    changes.append({'mode':mode,'kind':kind,'period':period,'prior':old,'new':new})
            db.execute('INSERT INTO reset_audit VALUES(?,?,?,?,?,?,?)', (operation_id,actor,account,encoded,int(reset_daily),utc,canonical(changes)))
            return 'reset'

    def account_summary(self, account: int, mode: str, *, authorized: bool, allowance: Allowance, read_only=False, staged_only=True) -> dict:
        account_id(account); mode_id(mode)
        with self._transaction(read_only=read_only) as db:
            _, limits, _, day, month = self._state(db, read_only=read_only)
            allowance = self._effective_allowance(db, account, mode, authorized, allowance)
            if type(allowance) is not Allowance:
                raise Refused('invalid_allowance')
            allowance.validate()
            eligible = authorized is True and (limits.rate(mode) is not None or not staged_only)
            effective = allowance if eligible else Allowance(0,0)
            q = self._quota(db,account,mode,day,month)
            remaining = max(0,effective.monthly-q['month_used'])
            if effective.daily is not None:
                remaining = min(remaining,max(0,effective.daily-q['day_used']))
            return {**q,'effective_daily':effective.daily,'effective_monthly':effective.monthly,'remaining':remaining,'day':day,'month':month}

    def summary(self) -> dict:
        """Trusted administrative readback; no queries, documents, or profiles."""
        with self._transaction() as db:
            row, limits, _, day, month = self._state(db)
            b = self._budget(db,month)
            return {**b,'day':day,'month':month,'timezone':row['timezone'],'paused':bool(row['paused']),
                    'fault':row['fault'],'configuration_revision':row['revision'],
                    'dollar_limit':limits.dollars_micro,'token_limit':limits.tokens,
                    'advanced_reserve':limits.advanced_reserve_micro,
                    'available_cost':max(0,limits.dollars_micro-b['used_cost']),
                    'available_tokens':None if limits.tokens is None else max(0,limits.tokens-b['used_tokens'])}
