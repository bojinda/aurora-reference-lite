"""Private channel adapter for configured Standard research.

Caller owns listener, private credential provisioning and lifecycle; this module
registers no route and performs no approval, migration or network startup.
"""
from dataclasses import asdict
import time

import openai_adapter as adapter
import profile_authority as pa
from profile_channel import ChannelUnavailable, PHASE_SECONDS
from profile_indexed import IndexedResearchOwner, indexed_request
from usage_ledger import Refused


def _require(ok):
    if not ok:
        raise ChannelUnavailable()


def research_reason(reason):
    if reason in ('site_daily_limit', 'query_policy_review_required', 'funding_openai_not_authorized',
                  'funding_openai_project_changed', 'provider_funding_not_authorized'):
        return reason
    if reason in ('paused', 'pause_required'): return 'paused'
    if reason in ('daily_quota', 'monthly_quota', 'quota_disabled'): return 'allowance'
    if reason.startswith('provider_dollar_limit_'):
        return 'spending_limit'
    if reason in ('global_limit', 'dollar_limit', 'token_limit', 'advanced_reserve', 'migration_allocation_exceeded'):
        return 'spending_limit'
    if reason in ('evidence_limit', 'embedding_query_limit',
                  'semantic_diagnostic_invalid','semantic_prompt_invalid','semantic_diagnostic_unconfirmed','semantic_diagnostic_limit',
                  'semantic_protection_does_not_fit','semantic_refinement_does_not_fit',
                  'openai_embedding_model_unavailable','semantic_count_unavailable','semantic_provider_unavailable','input_count_unavailable', 'provider_unavailable',
                  'provider_incomplete', 'provider_refusal', 'provider_failed', 'provider_cancelled'):
        return reason
    if reason in ('profile_changed', 'profile_not_enabled', 'live_profile_mismatch',
                  'ordinary_profile_unavailable', 'policy_snapshot_unavailable'): return 'profile_changed'
    if reason == 'duplicate_request': return 'duplicate'
    return 'unavailable'


def serve_channel(channel, owner, *, hosted_activation=None):
    """Run one authenticated exchange. The owner handles spending and settlement."""
    from profile_research import ResearchOwner
    _require(isinstance(owner, ResearchOwner))
    _, initial = channel.receive({b'I'})
    check_activation = None
    if isinstance(owner, IndexedResearchOwner):
        raw = adapter.decode(initial, pa.MAX_FRAME)
        _require(raw.get('schema') == 2)
        try:
            final = indexed_request(channel, raw, owner)
            if final is not None and final['status'] != 'settled':
                final['reason'] = research_reason(final['reason'])
        except (adapter.AdapterError, Refused) as exc:
            reason = research_reason(exc.reason)
            final = dict(schema=2, request_id=raw.get('request_id'),
                         status='unconfirmed' if reason == 'duplicate' else 'refused',
                         reason=reason, binding=None, answer=None, citations=[])
        except Exception:
            final = dict(schema=2, request_id=raw.get('request_id'), status='unconfirmed',
                         reason='unavailable', binding=None, answer=None, citations=[])
        if final is not None:
            channel.send(b'F', adapter.canonical(final))
            return
        # A direct, source-verified match was checked against the PHP
        # evidence byte-for-byte. Reuse the existing single-stage flow.
        settings = raw.pop('hybrid')
        raw.pop('work')
        if hosted_activation is not None:
            policy = adapter.canonical(raw['policy'])

            def check_activation():
                owner.check_hosted_activation(policy, settings, hosted_activation)
        raw['schema'] = 1
        initial = adapter.canonical(raw)
    intent = pa.read_intent(initial)
    # Free outcomes must be handled by WordPress before opening the channel.
    _require(not intent.free)
    binding = None
    phases = []

    def exchange(body):
        nonlocal binding
        challenge = adapter.decode(body, pa.MAX_FRAME)
        _require(len(phases) < len(pa.PHASES) and challenge['phase'] == pa.PHASES[len(phases)]
                 and challenge['binding']['request_id'] == intent.request_id)
        if binding is None:
            binding = challenge['binding']
        _require(challenge['binding'] == binding)
        end = time.monotonic() + PHASE_SECONDS
        channel.send(b'C', body, deadline=end)
        _, reply = channel.receive({b'R'}, deadline=end)
        phases.append(challenge['phase'])
        return reply

    try:
        result = owner.execute_research(intent, exchange, check_activation=check_activation)
    except Refused as exc:
        # Do not infer that arbitrary failures outside the owner are free.
        final = dict(schema=1, request_id=intent.request_id, status='refused',
                     binding=None, answer=None, citations=[])
        reason = research_reason(exc.reason)
        if reason == 'duplicate':
            final['status'] = 'unconfirmed'
    except Exception:
        final = dict(schema=1, request_id=intent.request_id, status='unconfirmed',
                     binding=None, answer=None, citations=[])
        reason = 'unavailable'
    else:
        _require(result.request_id == intent.request_id and
                 result.status in ('settled', 'refused', 'withheld', 'reconcile', 'unconfirmed'))
        answer, citations, disclosed = None, [], None
        if result.status == 'settled':
            _require(phases == list(pa.PHASES) and binding is not None and result.answer is not None)
            answer = asdict(result.answer)
            citations = [asdict(c) for c in result.citations]
            disclosed = binding
        # No raw provider reply, usage inference or error details are sent.
        status = result.status
        # The ordinary published owner returns withheld only after measured
        # settlement. A transport failure still has its own unknown outcome.
        if status == 'withheld':
            status = 'settled_withheld'
        final = dict(schema=1, request_id=intent.request_id, status=status,
                     binding=disclosed, answer=answer, citations=citations)
        reason = 'none' if result.status == 'settled' else research_reason(result.reason)
    final.update(schema=2, reason=reason)
    channel.send(b'F', adapter.canonical(final))
