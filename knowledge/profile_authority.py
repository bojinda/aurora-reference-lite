"""Request-local phase challenge contract, not a network service or a spending grant.

The trusted same-request PHP peer performs the actual session and scope checks.
Only a future private authenticated duplex service may supply its exchange;
never accept these objects from browser requests. No secret or session token
crosses the boundary. Current operational owners and transports stay locked.
"""
from dataclasses import asdict, dataclass, field
import secrets
import time

import execution_profile as ep
import openai_adapter as adapter
from live_execution import Authority, Target, QUALIFICATION_RID
from profile_snapshot import inputs_from_php
from profile_channel import SESSION_SECONDS
from quota_admin import Subject
from usage_ledger import Refused

PHASES = ('before_reserve', 'before_count', 'before_claim', 'before_disclosure')
MAX_FRAME = 512_000
PHASE_SECONDS = 15.0


def _check(ok):
    if not ok:
        raise Refused('research_authority_unavailable')


def _shape(value, keys):
    _check(type(value) is dict and set(value) == set(keys.split()))


def _subject(value, mode):
    _shape(value, 'account roles modes')
    roles, modes = value['roles'], value['modes']
    _check(type(roles) is list and bool(roles) and all(type(x) is str for x in roles)
           and roles == sorted(roles) and type(modes) is list
           and modes in (['standard'], ['standard', 'advanced']) and mode in modes)
    subject = Subject(value['account'], tuple(roles), tuple(modes))
    subject.validate()
    return subject


@dataclass(frozen=True, repr=False)
class ResearchIntent:
    request_id: str
    mode: str
    question: str = field(repr=False)
    subject: Subject
    revision: str
    _evidence: bytes = field(repr=False)
    _policy: bytes = field(repr=False)

    @property
    def evidence(self):
        return adapter.decode(self._evidence, MAX_FRAME)

    @property
    def policy_bytes(self):
        return self._policy

    @property
    def free(self):
        return self.evidence['status'] != 'candidate_evidence'

    def __repr__(self):
        return 'ResearchIntent(<private>)'


def read_intent(body):
    """Parse initial snapshot received from the trusted PHP peer only."""
    try:
        raw = adapter.decode(body, MAX_FRAME)
        _shape(raw, 'schema request_id mode question subject revision evidence policy')
        _check(type(raw['schema']) is int and raw['schema'] == 1 and
               type(raw['request_id']) is str and len(raw['request_id']) == 32 and
               all(c in '0123456789abcdef' for c in raw['request_id']) and
               raw['request_id'] != QUALIFICATION_RID and
               raw['mode'] == 'standard' and ep._hex(raw['revision']))
        adapter.text(raw['question'], 4000, 'invalid_question')
        subject = _subject(raw['subject'], raw['mode'])
        ev = raw['evidence']
        _check(adapter.published_evidence(ev))
        adapter.evidence_data(ev)
        _shape(raw['policy'], 'schema saved_policy php_core_digest php_policy_digest php_instructions_digest')
        return ResearchIntent(raw['request_id'], raw['mode'], raw['question'], subject,
                              raw['revision'], adapter.canonical(ev), adapter.canonical(raw['policy']))
    except Exception:
        raise Refused('research_authority_unavailable') from None


class AuthoritySession:
    """One invocation, ordered one-use challenges, fresh profile for each phase.

    exchange: trusted private peer, bytes -> bytes; must itself enforce a
    bounded I/O deadline. read_provider: owner-held fresh catalogue and
    non-secret credential revision. Neither callback is exposed to the browser.
    A receipt is valid for at most PHASE_SECONDS from challenge creation.
    The future real owner must check dispatch_window *after* durable claim
    and immediately before the wire; disclosure_window before release. This
    does not make external WordPress permission mutations atomic with SQLite.
    """
    def __init__(self, intent, exchange, read_provider, *, clock=time.monotonic):
        _check(type(intent) is ResearchIntent and not intent.free)
        self._intent = intent
        self._exchange = exchange
        self._read_provider = read_provider
        self._clock = clock
        self._deadline = clock() + SESSION_SECONDS
        self._index = 0
        self._pending = None
        self._receipt = None
        self._closed = False
        self._count_used = False
        self._dispatch_used = False
        self._disclosure_used = False
        try:
            initial = self._inputs(intent.policy_bytes)
            self._bound = ep.bind_request(initial.plan(intent.mode), intent.question,
                                         intent.evidence, request_id=intent.request_id)
            b = self._bound.binding
            self._authority = Authority(intent.subject, Target(intent.mode, intent.evidence['collection'],
                                                               b.evidence_sha256, b.request_sha256), intent.revision)
            self._authority.validate(self._authority.target)
        except Exception:
            self.close()
            raise Refused('research_authority_unavailable') from None

    def __repr__(self):
        return 'AuthoritySession(<private>)'

    @property
    def bound(self):
        return self._bound

    @property
    def target(self):
        return self._authority.target

    def _inputs(self, policy_bytes):
        state, revision = self._read_provider()
        return inputs_from_php(policy_bytes, state, revision)

    def _within(self, deadline):
        return not self._closed and self._clock() < min(self._deadline, deadline)

    def read_current(self, mode, phase):
        try:
            _check(self._within(self._deadline) and self._pending is None and
                   self._index < len(PHASES) and PHASES[self._index] == phase and mode == self._intent.mode and
                   (phase != 'before_claim' or self._count_used) and
                   (phase != 'before_disclosure' or self._dispatch_used))
            deadline = self._clock() + PHASE_SECONDS
            challenge = {'schema': 1, 'phase': phase, 'nonce': secrets.token_hex(32),
                         'binding': asdict(self._bound.binding), 'mode': mode, 'collection': self.target.collection}
            # The exact challenge echo binds the receipt to this request, phase
            # and nonce; an earlier response cannot become the new authority.
            response = adapter.decode(self._exchange(adapter.canonical(challenge)), MAX_FRAME)
            _shape(response, 'schema challenge subject revision policy')
            _check(self._within(deadline) and type(response['schema']) is int and response['schema'] == 1 and
                   adapter.canonical(response['challenge']) == adapter.canonical(challenge) and
                   _subject(response['subject'], mode) == self._intent.subject and
                   response['revision'] == self._intent.revision and
                   adapter.canonical(response['policy']) == self._intent.policy_bytes)
            inputs = self._inputs(self._intent.policy_bytes)
            _check(inputs.plan(mode) == self._bound.plan and self._within(deadline))
            self._pending = (phase, deadline)
            return inputs
        except Exception:
            self.close()
            raise Refused('research_authority_unavailable') from None

    def authorize(self, target, phase):
        try:
            _check(self._pending is not None and target == self.target and
                   self._pending[0] == phase and self._within(self._pending[1]))
            self._receipt = self._pending
            self._pending = None
            self._index += 1
            return self._authority
        except Exception:
            self.close()
            raise Refused('research_authority_unavailable') from None

    def count_window(self):
        """One use; check at the count wire entry."""
        try:
            _check(not self._count_used and self._index == 2 and self._pending is None and
                   self._receipt is not None and self._receipt[0] == 'before_count' and self._within(self._receipt[1]))
            self._count_used = True
        except Exception:
            self.close()
            raise Refused('research_authority_unavailable') from None

    def dispatch_window(self):
        """One use; future real owner checks immediately before wire entry."""
        try:
            _check(not self._dispatch_used and self._index == 3 and self._pending is None and
                   self._receipt is not None and self._receipt[0] == 'before_claim' and self._within(self._receipt[1]))
            self._dispatch_used = True
        except Exception:
            self.close()
            raise Refused('research_authority_unavailable') from None

    def disclosure_window(self):
        try:
            _check(self._dispatch_used and not self._disclosure_used and self._index == 4 and self._pending is None and
                   self._receipt is not None and self._receipt[0] == 'before_disclosure' and self._within(self._receipt[1]))
            self._disclosure_used = True
            self.close()
        except Exception:
            self.close()
            raise Refused('research_authority_unavailable') from None

    def close(self):
        self._closed = True
        self._pending = None
        self._receipt = None
