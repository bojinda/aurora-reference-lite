"""Authorized published hybrid research on the existing private channel."""
from dataclasses import asdict
import json
from pathlib import Path
import secrets
import time

import openai_adapter as adapter
import openai_embeddings as embedding
import profile_authority as pa
from document_intake import private_dir
from document_jobs import Queue
from embedding_execution import Activation, EmbeddingOwner, Permission, ask_binding, selector_passes
from embedding_index import Publication, Store
from profile_channel import PHASE_SECONDS
from provider_management import credential_revision
from provider_connections import DEFAULT, CONNECTIONS
from usage_ledger import Refused, opaque_id


QUALIFIED_ANSWER_RECORD = '6100994aa08c7b6572f8df97cfeb2d147c9ea126a78fcc8c31e9afec12d55018'


class PublishedReader(Queue):
    def __init__(self, root):
        # Queue construction provisions intake state. This peer uses the
        # reviewed publication methods against a read-only source mount.
        self.root = private_dir(root)
        self.jobs = self.root / 'jobs'


class IndexedResearchOwner(EmbeddingOwner):
    """The existing exclusive owner with read-only published sources and indexes."""

    def __init__(self, directory, *, workspace, vectors, tokenizer, project, credential_directory=None, managed=False, owner_fd=None):
        self.reader = PublishedReader(workspace)
        self.store = Store(vectors)
        self.tokenizer = tokenizer
        self.project = project if isinstance(project, str) and embedding.PROJECT_ID.fullmatch(project) else None
        self._selected_project = None
        self._embedding_credentials = Path(credential_directory or directory)
        # Confirm the local asset before accepting an activation or a question.
        embedding.load_tokenizer(tokenizer)
        super().__init__(directory, managed=managed, owner_fd=owner_fd)

    @property
    def provider_project(self):
        return self._selected_project

    @property
    def embedding_credential_directory(self):
        return self._embedding_credentials

    def activation(self, policy, settings):
        _, activation = indexed_activation(self.reader, self.store, self.project, None,
                                           self._plan(policy), settings, provider_directory=self.directory,
                                           embedding_directory=self.embedding_credential_directory)
        self._selected_project = activation.allocation_scope
        return activation

    def _indexed_status(self, activation, *, request_id=None, require_allocation=False):
        result = super()._status(activation.plan, require_allocation=require_allocation)
        with self._ledger._transaction() as db:
            if request_id is not None:
                self._ledger._check_new_request(db, request_id)
            active = db.execute('SELECT identity FROM embedding_activation WHERE singleton=1').fetchone()
        identity = active['identity'] if active else None
        if request_id is not None:
            result['registered'] = (result['active_profile_identity'] == activation.plan.identity
                                    and identity == activation.authorization_identity)
        return dict(result, profile_identity=activation.identity, active_profile_identity=identity,
                    enabled=result['enabled'] and identity == activation.authorization_identity,
                    max_input_tokens=activation.plan.profile.max_input_tokens,
                    max_output_tokens=activation.plan.profile.max_output_tokens)

    def check_hosted_activation(self, policy, settings, expected):
        # Direct lookup still depends on the activation that admitted this
        # hosted request, even though it does not use vectors for retrieval.
        try:
            activation = self.activation(policy, settings)
            adapter.require(activation.identity == expected, 'profile_changed')
        except (OSError, ValueError):
            raise Refused('profile_changed') from None
        status = self._indexed_status(activation, require_allocation=True)
        if status['paused']:
            raise Refused('paused')
        if not status['enabled']:
            raise Refused('profile_changed')


def curated_modes():
    packaged = Path(__file__).with_name('research-modes.json')
    source = packaged.parents[1] / 'plugin/aurora-reference/resources/research-modes.json'
    return json.loads((packaged if packaged.is_file() else source).read_bytes())


def indexed_activation(reader, store, project, revision, plan, settings, *, provider_directory,
                       embedding_directory=None):
    adapter.fields(settings, ('model', 'evidence_budget', 'research_mode', 'configuration'),
                   reason='invalid_indexed_settings')
    modes = curated_modes()
    mode = settings['research_mode']
    arm = {'fast': 'A', 'evidence-first': 'B', 'economy': 'C'}.get(mode) if isinstance(mode, str) else None
    adapter.require(arm is not None, 'invalid_indexed_settings')
    selection = modes['common'] | modes['arms'][arm]
    adapter.require(settings == modes['indexed'] | {'research_mode': mode, 'configuration': selection},
                    'invalid_indexed_settings')
    profile = plan.profile
    adapter.require(plan.model_revision == QUALIFIED_ANSWER_RECORD and
                    (profile.model, profile.reasoning_effort, profile.max_input_tokens,
                     profile.max_output_tokens) == ('gpt-6.2-sol', 'medium', 16000, 2048),
                    'approved_answer_model_required')
    if not isinstance(project, str) or not embedding.PROJECT_ID.fullmatch(project):
        raise Refused('project_required')
    if revision is None:
        revision = credential_revision(embedding_directory or provider_directory)
    if revision in ('missing', None):
        raise Refused('credential_unavailable')
    config = embedding.EmbeddingConfig(settings['model'], revision, project=project)
    publication, _ = Publication.current(reader)
    try:
        index = store.read(publication, config)
    except FileNotFoundError:
        raise Refused('openai_embedding_index_unavailable') from None
    return publication, Activation(plan, config, publication.snapshot, index.identity, settings['evidence_budget'],
                          adapter.canonical(selection), embedding.digest(modes))


def indexed_request(channel, raw, owner):
    """Return a staged final, or direct evidence for the existing answer owner."""
    adapter.fields(raw, ('schema', 'request_id', 'mode', 'question', 'subject', 'revision',
                         'evidence', 'policy', 'hybrid', 'work'), reason='indexed_research_authority_required')
    adapter.require('research_mode' in raw['hybrid'], 'indexed_research_authority_required')
    rid = opaque_id(raw['request_id'])
    subject = pa._subject(raw['subject'], raw['mode'])
    adapter.require(raw['schema'] == 2 and raw['mode'] == 'standard' and
                    (subject.guest or {'administrator', 'registered'}.intersection(subject.roles)),
                    'indexed_research_authority_required')
    work = raw['work']
    work_keys = {'collections','selected','as_of','question','selections','context_revision','dimensions','evidence_budget'}
    adapter.fields(work, work_keys | ({'terminology','document'} & work.keys()))
    adapter.require(work['question'] == raw['question'] and raw['evidence'].get('as_of') == work['as_of'],
                    'indexed_research_question_changed')
    policy = adapter.canonical(raw['policy'])
    binding = None
    activation = owner.activation(policy, raw['hybrid'])
    adapter.require(work['evidence_budget'] == activation.evidence_budget, 'invalid_evidence_budget')
    status = owner._indexed_status(activation, request_id=rid, require_allocation=True)
    if status['paused'] and not status['fault'] and status['registered']:
        raise Refused('paused')
    adapter.require(status['enabled'] and activation.snapshot == raw['evidence'].get('snapshot'),
                    'profile_not_enabled')
    permission = Permission(subject, raw['revision'], ask_binding(rid, activation, work))
    schedule = selector_passes(activation.selection)
    exchange_phases = {'before_direct_reserve', 'before_query_reserve', 'before_embedding_claim', 'before_answer_claim', 'before_disclosure'}
    if schedule:
        channel.allow_extended_session()
    exchange_phases.update(f'before_{task}_{phase}' for task in schedule for phase in ('count','claim'))

    def exchange(phase, target, *, candidate=None, bound=None):
        challenge = dict(schema=2, phase=phase, nonce=secrets.token_hex(32), request_id=rid,
                         target=target, binding=bound, evidence=candidate)
        end = time.monotonic() + PHASE_SECONDS
        encoded = adapter.canonical(challenge)
        channel.send(b'C', encoded, deadline=end)
        _, response = channel.receive({b'R'}, deadline=end)
        if adapter.decode(response, pa.MAX_FRAME) != dict(
                schema=2, challenge_sha256=embedding.digest(challenge), subject=raw['subject'],
                revision=raw['revision'], policy=raw['policy'], hybrid=raw['hybrid']):
            raise Refused('research_authority_unavailable')

    def authority(phase, detail):
        if phase in exchange_phases:
            exchange(phase, detail)
        return permission

    def preflight(bound, evidence):
        nonlocal binding
        binding = asdict(bound.binding)
        exchange('before_indexed_count', embedding.digest(binding), candidate=evidence, bound=binding)
        return True

    outcome = owner.execute_indexed_ask(rid, permission, activation, owner.reader, owner.store, work,
                                        owner.tokenizer, authority, preflight, policy=policy, expected_direct=raw['evidence'])
    if outcome.status == 'direct':
        adapter.require(outcome.evidence == raw['evidence'], 'indexed_direct_evidence_changed')
        return None
    if outcome.status == 'settled' and outcome.execution is not None:
        execution = outcome.execution
        return dict(schema=2, request_id=rid, status='settled', reason='none', binding=binding,
                    answer=asdict(execution.answer), citations=[asdict(cite) for cite in execution.citations])
    status = 'unconfirmed' if outcome.status == 'unconfirmed' else (
        'settled_withheld' if outcome.status == 'settled_withheld' else 'refused')
    return dict(schema=2, request_id=rid, status=status, reason=outcome.reason,
                binding=None, answer=None, citations=[])
