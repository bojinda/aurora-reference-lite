"""Staged embedding execution under the same exclusive provider owner.

The staged entry points require a trusted request-local authority readback.
The WordPress bridge supplies the fresh research authority and request preflight.
"""
from dataclasses import asdict, dataclass, replace
import json
import time

import execution_profile as ep
from provider_connections import DEFAULT, FundingScope, allocation_scope, rate_connection
import openai_adapter as adapter
import openai_embeddings as embedding
import profile_https as wire
import semantic_diagnostics as semantic
from embedding_index import EXCERPT, Publication
from diagnostic_query import CURRENT_ASK, semantic_work
from embedding_ledger import EmbeddingLedger, Stage
from hybrid_retrieval import BALANCED, EXISTING_SCORING, retrieve, search_context
from lexical_normalization import EXISTING
from live_execution import ExecutionResult, QUALIFICATION_RID
from profile_research import ResearchOwner, supported
from profile_channel import PHASE_SECONDS
from provider_management import credential_revision
from usage_ledger import Units, Refused

QUERY_LIMIT = 1024
RETRIEVAL_DEFAULTS = dict(document_representation=EXCERPT, lexical_representation=EXISTING,
                           lexical_scoring=EXISTING_SCORING,
                           fusion_weight=BALANCED, article_promotion='on', evidence_budget='current')
SELECTION_DEFAULTS = dict(RETRIEVAL_DEFAULTS, bundle_strategy='greedy', qualification_timing='immediate',
                          protected_family_priority='off',
                          **{semantic.PANEL_SETTING: str(semantic.PANEL)})


def selector_passes(configuration):
    return {task: semantic.settings(configuration, task) for task in semantic.selected(configuration)}


def search_query_tokens(tokenizer, work):
    question = work['question']
    tokens = embedding.tokenize(tokenizer, question)
    if len(tokens) > QUERY_LIMIT:
        return None
    context = tuple(search_context(work))
    if not context:
        return tokens

    def encode(entries):
        sections = {}
        for label, value in entries:
            sections.setdefault(label, []).append(value)
        text = '\n'.join(f"{label}: {'; '.join(values)}" for label, values in sections.items())
        return embedding.tokenize(tokenizer, question + '\n\n' + text)

    expanded = encode(context)
    if len(expanded) <= QUERY_LIMIT:
        return expanded
    # Keep the whole question and include only complete optional entries.
    included = []
    for entry in context:
        candidate = encode([*included, entry])
        if len(candidate) <= QUERY_LIMIT:
            tokens = candidate
            included.append(entry)
    return tokens


@dataclass(frozen=True, repr=False)
class Activation:
    plan: ep.ProfilePlan
    config: embedding.EmbeddingConfig
    snapshot: str
    index_identity: str
    evidence_budget: int = 24
    ordinary_configuration: bytes | None = None
    curated_set: str | None = None
    @property
    def openai_project(self):
        return self.config.project

    @property
    def allocation_scope(self):
        return allocation_scope(self.openai_project, (DEFAULT.id,))

    def __post_init__(self):
        supported(self.plan)
        adapter.require(all(type(value) is str and adapter.HEX.fullmatch(value)
                            for value in (self.snapshot,self.index_identity)) and
                        type(self.evidence_budget) is int and 12 <= self.evidence_budget <= 32,
                        'invalid_embedding_activation')
    @property
    def selection(self):
        if self.ordinary_configuration is None:
            return CURRENT_ASK
        return SELECTION_DEFAULTS | adapter.decode(self.ordinary_configuration, adapter.MAX_BODY)

    @property
    def authorization_identity(self):
        if self.curated_set is None:
            return self.identity
        shared = replace(self, ordinary_configuration=None, curated_set=None)
        return embedding.digest(dict(contract='curated-research-v1', shared=shared.identity, modes=self.curated_set))

    @property
    def identity(self):
        backend = dict(config=asdict(self.config), rates=asdict(self.config.rates))
        bound = dict(contract='embedding-ask-v1',answer=self.plan.identity, **backend,
            vector=self.config.vector_identity,snapshot=self.snapshot,
            index=self.index_identity,selector='balanced-hybrid-v8',evidence_budget=self.evidence_budget,query_limit=QUERY_LIMIT)
        if self.ordinary_configuration is not None:
            config = self.selection
            passes = {task: semantic.settings(config, task) for task in semantic.selected(config)}
            bound['selector'] = dict(baseline=bound['selector'], configuration=config,
                                     semantic=semantic.preview(passes, candidate_limit=int(config[semantic.PANEL_SETTING])))
        return embedding.digest(bound)


@dataclass(frozen=True, repr=False)
class Permission:
    """Produced by the trusted authority peer, never decoded from browser inputs."""
    subject: object
    revision: str
    operation_digest: str
    index_collections: tuple[str,...] = ()

    def __post_init__(self):
        from quota_admin import Subject
        adapter.require(type(self.subject) is Subject and type(self.index_collections) is tuple
                        and len(self.index_collections)<=50 and
                        all(type(k) is str and bool(k) for k in self.index_collections),
                        'embedding_authority_required')
        self.subject.validate()
        adapter.require(all(type(v) is str and adapter.HEX.fullmatch(v)
                            for v in (self.revision,self.operation_digest)), 'embedding_authority_required')


@dataclass(frozen=True, repr=False)
class Outcome:
    status: str
    reason: str
    execution: ExecutionResult | None = None
    evidence: dict | None = None
    index_identity: str | None = None


def stage_for(request):
    return Stage(request.config.rates,Units(request.tokens,0,0),request.identity)


def answer_stage(bound,counted):
    return Stage(bound.plan.profile.rates,counted.prepared.bound,embedding.digest(asdict(bound.binding)), 'answer')


class DispatchWindow:
    def __init__(self):
        self.deadline = time.monotonic() + PHASE_SECONDS
        expires = wire.provider_dispatch_deadline.get()
        if expires is not None:
            self.deadline = min(self.deadline, expires)

    def check(self):
        if time.monotonic() >= self.deadline:
            raise Refused('embedding_authority_expired')

    def consume(self):
        self.check()
        self.deadline = 0


def settle_embedding(ledger, rid, ordinal, request, result):
    adapter.require(type(result) is embedding.Review,'unconfirmed_embedding_usage')
    settled = ledger.settle_stage(rid,ordinal,request.identity,result.receipt,Units(result.tokens,0,0))
    if not settled or result.reason=='embedding_meter_mismatch':
        with ledger._transaction() as db:
            ledger._latch(db,'embedding_meter_mismatch')
        raise Refused('embedding_meter_mismatch')
    if result.vectors is None:
        raise Refused(result.reason)
    return result


class EmbeddingOwner(ResearchOwner):
    _ledger_type = EmbeddingLedger

    @property
    def embedding_credential_directory(self):
        return self.directory

    def reconciliation_status(self, admin):
        from quota_admin import _admin
        _admin(admin)
        with self._operation():
            return self._ledger.reconciliation_status()

    def reconcile_usage(self, admin, rid, ordinal, decision, reference, *, receipt=None, actual=None):
        with self._operation():
            return self._ledger.reconcile(admin, rid, ordinal, decision, reference,
                                          receipt=receipt, actual=actual)

    def _status(self, plan, *, require_allocation=False):
        status = super()._status(plan, require_allocation=require_allocation)
        with self._ledger._transaction() as db:
            status['outstanding'] += db.execute(
                "SELECT count(*) FROM embedding_operation WHERE status IN ('open','uncertain')").fetchone()[0]
        return status

    def _fresh(self, read_authority, permission, phase, detail, check=None):
        window = DispatchWindow()
        self._check_owner()
        if self._broken or read_authority(phase,detail)!=permission:
            raise Refused('authorization_changed')
        if check is not None:
            check()
        window.check()
        return window

    def _close(self,rid,outcome):
        try:
            self._check_owner()
            state = self._ledger.finish(rid)
        except Exception:
            self._broken = True
            return Outcome('unconfirmed','settlement_unconfirmed')
        if state=='uncertain':
            return replace(outcome, status='unconfirmed')
        if state=='free' and outcome.status!='free':
            return replace(outcome, status='free')
        if state=='closed' and outcome.status=='free':
            return replace(outcome, status='settled_withheld')
        return outcome

    def _embedding(self, rid, ordinal, permission, outer, request, prepare_transport, read_authority, check,
                   *, document_index=False):
        try:
            send = prepare_transport(request)
        except wire.TransportUnavailable as exc:
            raise Refused(str(exc)) from None
        window = self._fresh(read_authority,permission,'before_embedding_claim',request.identity,check)
        stage = stage_for(request)
        adapter.require(credential_revision(self.embedding_credential_directory)==request.config.credential_revision,
                        'embedding_credential_changed')
        window.check()
        self._ledger.claim(rid, ordinal, permission.subject, outer, stage,
                           document_index=document_index, project=request.config.project)
        self._check_owner()
        window.consume()
        try:
            result = send(request)
        except wire.ProviderNotReached:
            self._check_owner()
            self._ledger.cancel_untransmitted_stage(rid, ordinal, request.identity)
            raise Refused('provider_unavailable') from None
        self._check_owner()
        return settle_embedding(self._ledger,rid,ordinal,request,result)

    def prepare_embedding(self, request):
        credential = wire.read_bound_credential(self.embedding_credential_directory,request.config.credential_revision)
        return embedding.EmbeddingHTTPS(request,credential).send

    def _index_operation(self,rid,permission,requests,expected,read_authority,transport,
                         index_month_cap,check,accept,complete, *, reviewed_period=None):
        adapter.require(type(permission) is Permission and 'administrator' in permission.subject.roles
                        and 'standard' in permission.subject.modes,'embedding_not_permitted')
        adapter.require(permission.operation_digest==expected,'embedding_authority_binding')
        with self._operation():
            if not requests:
                self._fresh(read_authority,permission,'before_index_install',expected,check)
                return Outcome('free','index_reused',index_identity=complete())
            adapter.require(sum(r.tokens for r in requests)<=embedding.INDEX_TOKEN_LIMIT,'embedding_index_token_limit')
            self._fresh(read_authority,permission,'before_index_reserve',expected,check)
            project = requests[0].config.project
            adapter.require(all(request.config.project == project for request in requests), 'embedding_project_changed')
            self._ledger.start(rid,'index',permission.subject,expected,tuple(map(stage_for,requests)),
                               index_month_cap=index_month_cap, project=project, reviewed_period=reviewed_period)
            try:
                for i,request in enumerate(requests):
                    result = self._embedding(rid, i, permission, expected, request, transport, read_authority,
                                             check, document_index=True)
                    accept(i,result)
                self._fresh(read_authority,permission,'before_index_install',expected,check)
                outcome = Outcome('settled','embedding_index_complete',index_identity=complete())
            except Refused as exc:
                outcome = Outcome('free',exc.reason)
            except Exception:
                outcome = Outcome('free','embedding_index_unavailable')
            return self._close(rid,outcome)

    def build_index(self,rid,permission,build,read_authority,*,index_month_cap,prepare_transport=None,reviewed_period=None):
        adapter.require(type(permission) is Permission and
                        set(build.publication.collections)<=set(permission.index_collections),
                        'embedding_index_scope_denied')
        requests = tuple(request for _,request in build.work)
        binding = index_binding(rid,build,index_month_cap)

        def check():
            current,_ = Publication.current(build.reader)
            if current!=build.publication or index_binding(rid,build,index_month_cap)!=binding:
                raise Refused('embedding_publication_changed')

        prepare = prepare_transport or self.prepare_embedding
        return self._index_operation(rid,permission,requests,binding,read_authority,prepare,index_month_cap,
                                     check,lambda i,r:build.accept(build.work[i][0],r),
                                     lambda:build.install().identity, reviewed_period=reviewed_period)

    def _semantic_stage(self, rid, ordinal, permission, outer, key_revision, task, data, aliases, records,
                        read_authority, check, dispatch, *, skipped=(), project=None, openai_project=None):
        draft = wire.stage_draft(task, data)
        target = dict(contract=semantic.CONTRACT, outer=outer, task=task,
                      request=draft.sha256, profile=asdict(draft.profile),
                      aliases=aliases, sources=records, credential=key_revision)
        binding = embedding.digest(target)
        key_directory = self.directory
        connection = wire.stage_connection(task, data)
        if openai_project is None:
            openai_project = project.project if isinstance(project, FundingScope) else project
        credential_args = dict(project=openai_project)
        credential = wire.read_bound_credential(key_directory, key_revision, **credential_args)
        window = self._fresh(read_authority, permission, f'before_{task}_count', binding, check)
        self._ledger.check_stage_count(rid, project=project)
        window.consume()
        try:
            prepare = ep.FORMATS[connection.contract].prepare_count
            measured = prepare(draft, *dispatch(task, data, draft, credential, count=True))
        except wire.ProviderNotReached:
            raise Refused('semantic_provider_unavailable') from None
        except wire.TransportUnavailable:
            raise Refused('semantic_count_unavailable') from None
        except Refused as exc:
            if exc.reason == 'evidence_limit':
                raise Refused('semantic_diagnostic_limit') from None
            raise Refused('semantic_count_unavailable') from None
        stage = Stage(draft.profile.rates, measured.bound, binding, task)
        window = self._fresh(read_authority, permission, f'before_{task}_claim', binding, check)
        adapter.require(wire.read_bound_credential(key_directory, key_revision, **credential_args)
                        == credential, 'credential_changed')
        window.check()
        self._ledger.claim(rid, ordinal, permission.subject, outer, stage, skipped=skipped, project=project)
        self._check_owner()
        window.consume()
        try:
            status, body = dispatch(task, data, draft, credential, count=False)
        except wire.ProviderNotReached:
            self._check_owner()
            self._ledger.cancel_untransmitted_stage(rid, ordinal, binding)
            raise Refused('semantic_provider_unavailable') from None
        except wire.TransportUnavailable:
            raise Refused('semantic_diagnostic_unconfirmed') from None
        self._check_owner()
        adapter.require(status == 200, 'semantic_diagnostic_unconfirmed')
        try:
            response = adapter.decode(body, adapter.MAX_RESPONSE)
            adapter.require(type(response) is dict, 'semantic_diagnostic_unconfirmed')
            meter = adapter.read_usage(measured, response)
        except (adapter.AdapterError, ValueError, TypeError, RecursionError):
            raise Refused('semantic_diagnostic_unconfirmed') from None
        settled = self._ledger.settle_stage(rid, ordinal, binding, meter.response_id, meter.units)
        if not settled or connection.exact_count and meter.units.input_tokens != measured.bound.input_tokens:
            if settled:
                with self._ledger._transaction() as db:
                    self._ledger._latch(db, 'answer_requires_reconciliation')
            raise Refused('semantic_diagnostic_unconfirmed')
        try:
            return semantic.response(task, aliases, adapter.read_output_text(response))
        except (adapter.AdapterError, ValueError, TypeError, RecursionError):
            raise Refused('semantic_diagnostic_invalid') from None

    def execute_indexed_ask(self, rid, permission, activation, reader, store, work, tokenizer_path,
                            read_authority, answer_preflight, *, policy,
                            prepare_embedding=None, answer_transport=None, semantic_transport=None, expected_direct=None):
        ordinary = activation.selection
        passes = selector_passes(ordinary)
        schedule = tuple(passes)
        adapter.require(rid != QUALIFICATION_RID and type(permission) is Permission and
                        'standard' in permission.subject.modes, 'embedding_not_permitted')
        supported(activation.plan)
        work = adapter.decode(adapter.canonical(work), 64_000)
        outer = ask_binding(rid, activation, work)
        adapter.require(permission.operation_digest == outer, 'embedding_authority_binding')
        question = work['question']
        project = activation.allocation_scope
        source_checks = {}
        skipped = set()
        sender = semantic_transport or wire.semantic_dispatch

        def request_fits(payload):
            try:
                ep.bind_request(activation.plan, question, dict(payload, status='candidate_evidence'), request_id=rid)
            except adapter.AdapterError as exc:
                if exc.reason == 'request_too_large':
                    return False
                raise
            return True

        def check():
            if reader._publications()[-1:] != [activation.snapshot]:
                raise Refused('embedding_publication_changed')
            adapter.require(self._plan(policy) == activation.plan, 'embedding_profile_changed')
            self._ledger.current(activation.plan, project=project)
            store.verify_identity(index.publication, activation.config, activation.index_identity)
            for verify, expected in source_checks.values():
                if verify() != expected:
                    raise Refused('evidence_changed')

        def run_semantic(task, data, aliases, verified):
            records = verified()
            source_checks[task] = (verified, records)
            return self._semantic_stage(
                rid, schedule.index(task) + 1, permission, outer, activation.plan.credential_revision, task,
                dict(options=passes[task], input=dict(data, **semantic.source_register(records))), aliases, records,
                read_authority, check, sender, skipped=skipped, project=project,
                openai_project=activation.openai_project)

        def select(vector, *, bind_evidence=None):
            limit = ordinary['evidence_budget']
            return retrieve(reader, work, index, vector, evidence_budget=activation.evidence_budget,
                            request_fits=request_fits, relevance_first=ordinary['allocation'] == 'relevance-first',
                            hybrid_evidence_budget=activation.evidence_budget if limit == 'current' else int(limit),
                            bundle_strategy=ordinary['bundle_strategy'], qualification_timing=ordinary['qualification_timing'],
                            protected_family_priority=ordinary['protected_family_priority'] == 'on',
                            protection_candidate_limit=int(ordinary[semantic.PANEL_SETTING]),
                            semantic_passes=passes or None, semantic_run=run_semantic,
                            lexical_representation=ordinary['lexical_representation'],
                            lexical_scoring=ordinary['lexical_scoring'], fusion_weight=ordinary['fusion_weight'],
                            article_aware=ordinary['article_promotion'] == 'on', bind_evidence=bind_evidence)

        with self._operation():
            self._fresh(read_authority, permission, 'before_retrieval', outer)
            publication, _ = Publication.current(reader)
            if publication.snapshot != activation.snapshot:
                raise Refused('embedding_publication_changed')
            index = store.read(publication, activation.config)
            check()
            initial = retrieve(reader, work, index, evidence_budget=activation.evidence_budget)
            direct = initial.get('status') != 'embedding_ready'
            request = None
            stages = ()
            if direct:
                if initial.get('evidence') and not request_fits(initial):
                    return Outcome('free', 'evidence_limit')
                if not initial.get('evidence') or not permission.subject.guest:
                    return Outcome('direct' if initial.get('evidence') else 'free',
                                   'existing_retrieval_path', evidence=initial)
                adapter.require(initial == expected_direct, 'indexed_direct_evidence_changed')
                # Guest exact lookup uses the normal staged answer and accounting.
                passes, schedule = {}, ()
            else:
                from managed_provider import require_embedding_model
                try:
                    require_embedding_model(self.embedding_credential_directory, activation.openai_project,
                                            activation.config.model)
                except Refused as error:
                    return Outcome('free', error.reason)
                tokenizer = embedding.load_tokenizer(tokenizer_path)
                tokens = search_query_tokens(tokenizer, semantic_work(work, ordinary['representation']))
                if tokens is None:
                    return Outcome('free', 'embedding_query_limit')
                request = embedding.Request(activation.config, (tokens,))
                stages = (stage_for(request),)
            for task in schedule:
                model = semantic.profile(task, passes[task])
                if credential_revision(self.directory, DEFAULT) != activation.plan.credential_revision:
                    return Outcome('free', 'semantic_provider_unavailable')
                stages += (Stage(model.rates, Units(model.max_input_tokens, model.max_output_tokens), None, task),)
            answer = activation.plan.profile
            stages += (Stage(answer.rates, Units(answer.max_input_tokens, answer.max_output_tokens), None, 'answer'),)
            phase = 'before_direct_reserve' if direct else 'before_query_reserve'
            self._fresh(read_authority, permission, phase, outer, check)
            self._ledger.start(rid, 'ask', permission.subject, outer, stages,
                               activation=activation.authorization_identity, project=project)
            try:
                recheck_evidence = None

                def bind_evidence(verify):
                    nonlocal recheck_evidence
                    recheck_evidence = verify

                if direct:
                    evidence = initial
                else:
                    result = self._embedding(rid, 0, permission, outer, request,
                                             prepare_embedding or self.prepare_embedding, read_authority, check)
                    self._fresh(read_authority, permission, 'before_hybrid_retrieval', outer, check)
                    evidence = select(result.vectors[0], bind_evidence=bind_evidence if passes else None)
                if evidence.get('status')!='candidate_evidence':
                    raise Refused('evidence_limit' if evidence.get('reason') in ('response_size', 'evidence_limit')
                                  else evidence.get('reason','no_generation_required'))
                if passes:
                    adapter.require(recheck_evidence is not None, 'evidence_changed')
                    for ordinal, task in enumerate(schedule, 1):
                        if task not in source_checks:
                            self._ledger.skip_unused_selector(rid, ordinal, task)
                            skipped.add(ordinal)

                def check_packet():
                    if passes:
                        recheck_evidence()
                    elif direct:
                        current = retrieve(reader, work, index, evidence_budget=activation.evidence_budget)
                        adapter.require(current == evidence, 'evidence_changed')
                    else:
                        adapter.require(select(result.vectors[0]) == evidence, 'evidence_changed')

                bound = ep.bind_request(activation.plan, question, evidence, request_id=rid)
                binding = embedding.digest(asdict(bound.binding))
                window = self._fresh(read_authority,permission,'before_count',binding,check)
                if answer_preflight(bound,evidence) is not True:
                    raise Refused('evidence_limit')
                if passes:
                    recheck_evidence()
                project = activation.allocation_scope
                self._ledger.check_stage_count(rid, project=project)
                credential = wire.answer_credential(self.directory, bound.plan, activation.openai_project)
                transport = (answer_transport or wire.ProfileHTTPS)(bound,question,evidence,credential)
                window.consume()
                try:
                    observed,status,body = transport.count(bound)
                except wire.ProviderNotReached:
                    raise Refused('provider_unavailable') from None
                except wire.TransportUnavailable:
                    raise Refused('input_count_unavailable') from None
                counted = ep.bind_count(bound,observed_binding=observed,status=status,body=body)
                stage = answer_stage(bound,counted)
                answer_ordinal = len(stages) - 1

                def check_answer():
                    check_packet()
                    check()
                    adapter.require(wire.answer_credential(self.directory, bound.plan, activation.openai_project)
                                    ==credential,'credential_changed')

                window = self._fresh(read_authority,permission,'before_answer_claim',binding,check_answer)
                self._ledger.claim(rid,answer_ordinal,permission.subject,outer,stage,skipped=skipped,project=project)
                self._check_owner()
                adapter.require(wire.answer_credential(self.directory, bound.plan, activation.openai_project)
                                ==credential,'credential_changed')
                window.consume()
                try:
                    status,body = transport.generate(bound,counted)
                except wire.ProviderNotReached:
                    self._check_owner()
                    self._ledger.cancel_untransmitted_stage(rid, answer_ordinal, binding)
                    raise Refused('provider_unavailable') from None
                self._check_owner()
                review = ep.review_answer(bound,counted.prepared,status,body)
                if review.usage is None:
                    if getattr(review,'response_id',None):
                        self._ledger.note_unmetered(rid,answer_ordinal,binding,review.response_id)
                    raise Refused(review.reason)
                meter = review.usage
                adapter.require(meter.rate_version==stage.rates.version and
                                meter.cost_micro==stage.rates.cost(meter.units),'answer_meter_changed')
                settled = self._ledger.settle_stage(rid,answer_ordinal,binding,meter.response_id,meter.units)
                count_mismatch = counted.prepared.estimated_input is None and meter.units.input_tokens != counted.prepared.bound.input_tokens
                if not settled or review.reconcile or count_mismatch:
                    if review.reconcile or count_mismatch:
                        with self._ledger._transaction() as db:
                            self._ledger._latch(db,'answer_requires_reconciliation')
                    raise Refused('answer_requires_reconciliation')
                self._fresh(read_authority,permission,'before_disclosure',binding,check)
                check_packet()
                if review.answer is None:
                    raise Refused(review.reason)
                execution = ExecutionResult(rid,'settled',review.reason,meter,review.answer,bound.draft.citations)
                outcome = Outcome('settled','ok',execution=execution,evidence=evidence)
            except (Refused,adapter.AdapterError) as exc:
                outcome = Outcome('free',exc.reason)
            except Exception:
                outcome = Outcome('free','embedding_research_unavailable')
            outcome = self._close(rid, outcome)
            if outcome.execution is not None:
                try:
                    self._fresh(read_authority,permission,'before_release',binding,check_answer if passes else check)
                except Exception:
                    return Outcome('settled_withheld','authorization_changed')
            return outcome


def ask_binding(rid, activation, work):
    return embedding.digest(dict(kind='indexed-ask', request_id=rid, activation=activation.identity, request=work))


def index_plan(build):
    plan = dict(publication=build.publication.identity, config=asdict(build.config),
                representation=build.representation, inputs=embedding.digest(build.rows),
                requests=[(keys, req.admission()) for keys, req in build.work])
    if build.reused_index is not None:
        plan['reused_index'] = build.reused_index
    return plan


def index_binding(rid, build, index_month_cap):
    return embedding.digest(dict(kind='document-index', request_id=rid, index_month_cap=index_month_cap,
                                 plan=index_plan(build)))
