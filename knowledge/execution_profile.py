"""M3G.1 offline binding of saved model and answer-policy snapshots.

Only trusted service code may supply the snapshots and count association. A
hash establishes identity, not provider qualification, authentication, or a
spending grant. No network, credential reads, ledger writes, persistence, or
running service changes. The legacy owner and wire remain unchanged.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field
from hashlib import sha256

import answer_policy as policy
from provider_connections import RESPONSES
from typing import Callable
import model_catalogue as models
import openai_adapter as adapter
from live_execution import QUALIFICATION_RID, count_body, prepare_count
from usage_ledger import Refused, opaque_id

PLAN_CONTRACT = 'profile-bound-text-v1'
MAX_REVISION = 2**53 - 1


def _digest(raw):
    return sha256(raw).hexdigest()


def _identity(value):
    return _digest(adapter.canonical(value))


def _require(condition, reason):
    if not condition:
        raise Refused(reason)


def _hex(value):
    return type(value) is str and adapter.HEX.fullmatch(value) is not None


def _revision(value):
    return type(value) is int and 1 <= value <= MAX_REVISION


def core_digest():
    return _identity({'core_version': policy.CORE_VERSION,
                      'core_instructions': policy.CORE_INSTRUCTIONS})


def _saved_policy(store):
    """Mirror the persisted M3F option shape, not the editor's unsaved default.

    History is validated but is neither a prompt input nor an authority source.
    The current policy and monotonically increasing save revision are bound.
    """
    try:
        if (type(store) is not dict or set(store) != {'schema', 'revision', 'policy', 'history'}
                or type(store['schema']) is not int or store['schema'] != 1
                or not _revision(store['revision']) or type(store['history']) is not list
                or len(store['history']) > 10):
            raise ValueError
        current = policy.AnswerPolicy.from_dict(store['policy'])
        previous = 0
        for record in store['history']:
            if (type(record) is not dict or set(record) != {'revision', 'policy'}
                    or not _revision(record['revision'])
                    or not previous < record['revision'] < store['revision']):
                raise ValueError
            policy.AnswerPolicy.from_dict(record['policy'])
            previous = record['revision']
        return current
    except (ValueError, TypeError, KeyError, RecursionError):
        raise Refused('saved_answer_policy_required') from None


@dataclass(frozen=True)
class ProfilePlan:
    """Immutable planned identity, never an activation or approval record."""
    mode: str
    catalogue_revision: int
    model_revision: str
    connection: str
    request_contract: str
    credential_revision: str
    policy_save_revision: int
    core_sha256: str
    policy_sha256: str
    instructions_sha256: str
    profile: adapter.Profile
    answer_policy: policy.AnswerPolicy = field(repr=False)

    @property
    def identity(self):
        return _identity(self.identity_document())

    def identity_document(self):
        # All fields needed to distinguish profiles are explicit; no secret or
        # raw instructions in this identity document. Content digest binds them.
        return {
            'contract': PLAN_CONTRACT, 'mode': self.mode,
            'catalogue_revision': self.catalogue_revision,
            'model_revision': self.model_revision,
            'connection': self.connection, 'request_contract': self.request_contract,
            'credential_revision': self.credential_revision,
            'policy_save_revision': self.policy_save_revision,
            'core_sha256': self.core_sha256, 'policy_sha256': self.policy_sha256,
            'instructions_sha256': self.instructions_sha256,
            'profile': asdict(self.profile),
        }

    def check_policy(self):
        _require(type(self.answer_policy) is policy.AnswerPolicy
                 and core_digest() == self.core_sha256
                 and self.answer_policy.revision == self.policy_sha256
                 and _digest(self.answer_policy.developer_instructions().encode('utf-8'))
                     == self.instructions_sha256, 'profile_policy_changed')


def plan_profile(catalogue, saved_policy, *, mode, credential_revision,
                 php_core_digest, php_policy_digest, php_instructions_digest):
    """Build from fresh, server-owned catalogue and WordPress option snapshots.

    php_* digests must come from the authoritative PHP composition for the
    same option read, not a browser or an echoed Python digest. The credential
    revision is the existing provider owner's non-secret file identity (never
    a hash of the key). Requiring a staged credential is not proof of validity.
    """
    _require(type(mode) is str and mode in models.MODES, 'invalid_mode')
    _require(_hex(credential_revision), 'credential_revision_required')
    # Canonical copies separate all mutable caller dictionaries/lists from the
    # plan. The eventual owner must acquire each snapshot consistently.
    state = adapter.decode(models.encoded(catalogue), models.MAX_BYTES)
    choice = state['assignments'][mode]
    _require(choice is not None, 'mode_unassigned')
    saved_policy = deepcopy(saved_policy)
    current = _saved_policy(saved_policy)
    core = core_digest()
    instructions = _digest(current.developer_instructions().encode('utf-8'))
    _require(_hex(php_core_digest) and php_core_digest == core
             and _hex(php_policy_digest) and php_policy_digest == current.revision
             and _hex(php_instructions_digest) and php_instructions_digest == instructions,
             'policy_composition_mismatch')
    record = next(m for m in state['models'] if m['id'] == choice['id'])
    profile = models.planned_config(state).profile(mode)
    return ProfilePlan(mode, state['revision'], record['id'], record['connection'],
                       record['contract'], credential_revision, saved_policy['revision'],
                       core, current.revision,
                       instructions, profile, current)


def require_current(plan, catalogue, saved_policy, *, credential_revision,
                    php_core_digest, php_policy_digest, php_instructions_digest):
    """Rebuild from NEW authoritative reads at an authorization boundary.

    Deliberately conservative: any catalogue revision or policy save change
    invalidates this plan, even if the selected values were later restored.
    The caller must still recheck account, scope, pilot, publication, budget,
    qualification and ownership; equality here alone grants nothing.
    """
    _require(type(plan) is ProfilePlan, 'invalid_profile_plan')
    plan.check_policy()
    latest = plan_profile(catalogue, saved_policy, mode=plan.mode,
                          credential_revision=credential_revision,
                          php_core_digest=php_core_digest,
                          php_policy_digest=php_policy_digest,
                          php_instructions_digest=php_instructions_digest)
    _require(latest == plan and latest.identity == plan.identity, 'profile_changed')


@dataclass(frozen=True)
class CountBinding:
    request_id: str
    profile_identity: str
    request_sha256: str
    count_sha256: str
    evidence_sha256: str
    citations_sha256: str


@dataclass(frozen=True)
class BoundDraft:
    """In-memory trusted draft; not a deserialization format or bearer token."""
    plan: ProfilePlan
    request_id: str
    draft: adapter.RequestDraft = field(repr=False)
    count_bytes: bytes = field(repr=False)
    evidence_sha256: str

    @property
    def binding(self):
        self.plan.check_policy()
        opaque_id(self.request_id)
        _require(self.request_id != QUALIFICATION_RID, 'historical_request_reserved')
        _require(self.draft.mode == self.plan.mode and self.draft.profile == self.plan.profile
                 and _hex(self.evidence_sha256), 'request_binding_changed')
        _require(answer_count_body(self.plan, self.draft) == self.count_bytes, 'request_binding_changed')
        return CountBinding(self.request_id, self.plan.identity, self.draft.sha256,
                            _digest(self.count_bytes), self.evidence_sha256,
                            _identity([asdict(c) for c in self.draft.citations]))


def _responses_count(draft, instructions=None):
    if instructions is None:
        return count_body(draft)
    raw = adapter.decode(draft.body, adapter.MAX_BODY)
    messages = raw['input']
    _require(type(messages) is list and len(messages) == 2
             and messages[0] == {'role': 'developer', 'content': instructions}
             and type(messages[1]) is dict and set(messages[1]) == {'role', 'content'}
             and messages[1]['role'] == 'user' and type(messages[1]['content']) is str
             and raw['reasoning'] == {'effort': draft.profile.reasoning_effort}
             and adapter.canonical(raw) == draft.body, 'request_binding_changed')
    return count_body(draft)


@dataclass(frozen=True)
class AnswerFormat:
    translate: Callable
    count_body: Callable
    prepare_count: Callable
    read_response: Callable


# Connections using the same wire format share the four functions.
FORMATS = {
    RESPONSES: AnswerFormat(lambda draft: draft, _responses_count, prepare_count, adapter.read_response),
}


def answer_count_body(plan, draft):
    _require(draft.profile == plan.profile, 'request_binding_changed')
    return FORMATS[plan.request_contract].count_body(draft, plan.answer_policy.developer_instructions())


def review_answer(bound, prepared, status, body):
    review = FORMATS[bound.plan.request_contract].read_response(prepared, status, body)
    return review


def bind_request(plan, question, evidence, *, request_id):
    """Use the existing adapter; no new output schema or history behavior."""
    _require(type(plan) is ProfilePlan, 'invalid_profile_plan')
    plan.check_policy()
    # Freeze the complete envelope, including metadata not sent to the model.
    # Authorization and dependency completeness still belong to retrieval.
    opaque_id(request_id)
    _require(request_id != QUALIFICATION_RID, 'historical_request_reserved')
    snapshot = deepcopy(evidence)
    config = adapter.DraftConfig(plan.profile if plan.mode == 'standard' else None,
                                 plan.profile if plan.mode == 'advanced' else None)
    draft = adapter.build_request(config, plan.mode, question, snapshot,
                                  answer_policy=plan.answer_policy)
    draft = FORMATS[plan.request_contract].translate(draft)
    return BoundDraft(plan, request_id, draft, answer_count_body(plan, draft),
                      _identity(snapshot))


@dataclass(frozen=True)
class BoundPrepared:
    binding: CountBinding
    prepared: adapter.PreparedRequest = field(repr=False)


def bind_count(bound, *, observed_binding, status, body):
    """Accept only a count associated by the trusted counter with this draft.

    Neither the binding nor the response JSON proves a count came from the provider.
    The owner and transport must supply that association locally without accepting
    a browser count, and enforce fresh authority and the full-cap reservation.
    """
    _require(type(bound) is BoundDraft, 'invalid_bound_request')
    expected = bound.binding
    _require(type(observed_binding) is CountBinding and observed_binding == expected,
             'count_binding_mismatch')
    prepare = FORMATS[bound.plan.request_contract].prepare_count
    return BoundPrepared(expected, prepare(bound.draft, status, body))
