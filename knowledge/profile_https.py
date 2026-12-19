"""Profile-aware provider transport for the existing execution owner.

Trusted callers supply current authority and durable accounting before dispatch.
The launcher requires an active owner operation through the worker lifetime.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from hashlib import sha256
import http.client
import os
import re
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path
from threading import Lock

import answer_policy as policy
import execution_profile as ep
import model_catalogue as models
from provider_connections import CONNECTIONS, DEFAULT, FundingScope
import openai_adapter as adapter
import openai_embeddings as embeddings
import semantic_diagnostics as semantic
from live_execution import (COUNT_PATH, GENERATE_PATH, ProviderSecret,
                            private_dir, check_private, provider_owner_fd,
                            provider_dispatch_deadline, provider_termination_deadline)
from openai_https import (CONNECT_TIMEOUT, IO_TIMEOUT, DEADLINE,
                          COUNT_RESPONSE_MAX, TransportUnavailable, _tls_context, _header)

CONTRACT = 'profile-https-candidate-v1'
PUBLISHED_CHOICES = frozenset(('standard', record['model'], effort)
                              for record, stages in models.qualified_models() if 'answer' in stages
                              for effort in record['efforts'] if effort in ('medium','high'))
MAX_ENVELOPE = 1_000_000
VERIFY_RESPONSE_MAX = 128_000
VERIFY_DEADLINE = 8.0
WORKER_DEADLINE = DEADLINE
GENERATION_DEADLINE = 300.0
# A comparison can use two selector passes per arm.
SEMANTIC_COUNT_DEADLINE = 30.0
SEMANTIC_GENERATION_DEADLINE = 150.0
# Worker-only frame, accepted only on a clean process exit.
NOT_TRANSMITTED = struct.pack('!I', 0)


class ProviderNotReached(TransportUnavailable):
    """The transport stopped before attempting the API POST."""


def _check(ok):
    if not ok:
        raise TransportUnavailable('provider_request_refused')


def _hex(v):
    return type(v) is str and adapter.HEX.fullmatch(v) is not None


def _check_plan(plan):
    _check(type(plan) is ep.ProfilePlan and type(plan.profile) is adapter.Profile)
    plan.check_policy()
    _check((plan.mode, plan.profile.model, plan.profile.reasoning_effort) in PUBLISHED_CHOICES)
    _check(plan.connection in CONNECTIONS and plan.request_contract == CONNECTIONS[plan.connection].contract
           and all(_hex(v) for v in (plan.model_revision, plan.credential_revision,
                                    plan.core_sha256, plan.policy_sha256, plan.instructions_sha256))
           and all(type(v) is int and 1 <= v <= ep.MAX_REVISION for v in
                   (plan.catalogue_revision, plan.policy_save_revision)))
    record = next((r for r in models.executable_records() if r['id'] == plan.model_revision
                   and r['model'] == plan.profile.model), None)
    _check(record is not None and record['connection'] == plan.connection and
           plan.profile.reasoning_effort in record['efforts'] and (record['source'] == 'preset' or
                                   (plan.mode, plan.profile.model, plan.profile.reasoning_effort) in PUBLISHED_CHOICES))
    _check(plan.model_revision == record['id'] and plan.profile == adapter.Profile(
        model=record['model'], rate_version=record['rate_version'],
        input_per_million=record['input_per_million'], output_per_million=record['output_per_million'],
        max_input_tokens=record['max_input_tokens'], max_output_tokens=record['max_output_tokens'],
        reasoning_effort=plan.profile.reasoning_effort))


def _secret(secret, connection=DEFAULT):
    _check(type(secret) is ProviderSecret and type(secret.value) is str)
    _check(connection.key_pattern.fullmatch(secret.value.encode('ascii')) is not None)


@dataclass(frozen=True, repr=False)
class BoundCredential:
    revision: str
    secret: ProviderSecret = field(repr=False)
    project: str | None = None

    def __repr__(self):
        return 'BoundCredential(<redacted>)'


def _credential_identity(info):
    # Exactly the existing management revision, not a hash of the API key.
    return sha256(repr((info.st_dev, info.st_ino, info.st_mtime_ns,
                        info.st_ctime_ns)).encode('ascii')).hexdigest()


def answer_credential(directory, plan, project):
    project = project.project if isinstance(project, FundingScope) else project
    return read_bound_credential(directory, plan.credential_revision, project=project)


def read_bound_credential(directory, expected_revision, *, project=None, connection=DEFAULT):
    """Read the exact private key revision through one file descriptor.

    The future service must call this under its exclusive owner/configuration
    lock and verify current revision again at dispatch; trusted local storage
    administration is outside the remote threat model. No implicit staging.
    """
    fd = None
    try:
        _check(_hex(expected_revision))
        _check(project is None or embeddings.PROJECT_ID.fullmatch(project))
        directory = private_dir(directory)
        path = directory / connection.key_file
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        before = os.fstat(fd)
        check_private(before, writable=False)
        _check(19 <= before.st_size <= 516 and _credential_identity(before) == expected_revision)
        raw = os.read(fd, 1024)
        after = os.fstat(fd)
        current = path.lstat()
        check_private(after, writable=False)
        check_private(current, writable=False)
        _check(len(raw) == before.st_size == after.st_size == current.st_size and
               _credential_identity(after) == expected_revision == _credential_identity(current))
        if raw.endswith(b'\n'):
            raw = raw[:-1]
        _check(connection.key_pattern.fullmatch(raw) is not None)
        result = BoundCredential(expected_revision, ProviderSecret(raw.decode('ascii')), project)
        _secret(result.secret, connection)
        return result
    except Exception:
        raise TransportUnavailable('provider_credential_unavailable') from None
    finally:
        if fd is not None:
            os.close(fd)

def _restore_plan(raw):
    _check(type(raw) is dict and set(raw) == {f.name for f in fields(ep.ProfilePlan)})
    plan = ep.ProfilePlan(**{**raw, 'profile': adapter.Profile.from_dict(raw['profile']),
                             'answer_policy': policy.AnswerPolicy.from_dict(raw['answer_policy'])})
    _check_plan(plan)
    return plan


def _rebuild(plan, question, evidence, request_id):
    _check_plan(plan)
    _check(adapter.published_evidence(evidence))
    return ep.bind_request(plan, question, evidence, request_id=request_id)


class ProfileHTTPS:
    """A single bound count/generation pair, constructed by the execution owner.

    No raw-body public method, endpoint override, retry, implicit count or
    fallback. A failed/malformed count permanently consumes this instance;
    generation is consumed before transport, including uncertain outcomes.
    A caller must obtain a bound credential under the exclusive owner lock,
    recheck current configuration and hold a durable reserve/claim. The
    transport is not a spending grant.
    """
    def __init__(self, bound, question, evidence, credential):
        try:
            _check(type(credential) is BoundCredential)
            _secret(credential.secret, CONNECTIONS[bound.plan.connection])
            _check(type(bound) is ep.BoundDraft and credential.revision == bound.plan.credential_revision)
            frozen = adapter.canonical(evidence)
            snapshot = adapter.decode(frozen, MAX_ENVELOPE)
            rebuilt = _rebuild(bound.plan, question, snapshot, bound.request_id)
            _check(rebuilt == bound and rebuilt.binding == bound.binding)
            self._project = credential.project
            _check(self._project is None or embeddings.PROJECT_ID.fullmatch(self._project))
            self._intent = adapter.canonical({'contract': CONTRACT, 'plan': asdict(rebuilt.plan),
                'question': question, 'evidence': snapshot, 'request_id': rebuilt.request_id,
                'binding': asdict(rebuilt.binding)})
            _check(len(self._intent) <= MAX_ENVELOPE - 2048)
        except Exception:
            raise TransportUnavailable('provider_request_refused') from None
        self._bound = rebuilt
        self._secret = credential.secret
        self._phase = 'new'
        self._counted = None
        self._lock = Lock()

    def __repr__(self):
        return 'ProfileHTTPS(<redacted>)'

    def _match(self, bound):
        try:
            _check(type(bound) is ep.BoundDraft and bound == self._bound and
                   bound.binding == self._bound.binding)
        except Exception:
            raise TransportUnavailable('provider_request_refused') from None

    def _send(self, phase):
        try:
            intent = adapter.decode(self._intent, MAX_ENVELOPE)
            request = adapter.canonical({'intent': intent, 'phase': phase,
                                         'credential': self._secret.value,
                                         **({'project': self._project} if self._project is not None else {})})
            _check(len(request) <= MAX_ENVELOPE)
            return _run_worker(request, COUNT_RESPONSE_MAX if phase == 'count' else adapter.MAX_RESPONSE)
        except ProviderNotReached:
            raise
        except Exception:
            raise TransportUnavailable('provider_response_unconfirmed') from None

    def count(self, bound):
        with self._lock:
            self._match(bound)
            _check(self._phase == 'new')
            self._phase = 'closed'
            status, body = self._send('count')
            binding = self._bound.binding  # assigned locally, never echoed by provider
            try:
                self._counted = ep.bind_count(self._bound, observed_binding=binding, status=status, body=body)
            except Exception:
                # Owner may inspect the refusal and cancel the unstarted reservation.
                return binding, status, body
            self._phase = 'counted'
            return binding, status, body

    def generate(self, bound, counted):
        with self._lock:
            self._match(bound)
            _check(self._phase == 'counted' and type(counted) is ep.BoundPrepared and
                   counted == self._counted and counted.binding == self._bound.binding)
            self._phase = 'closed'  # before a worker can be launched
            return self._send('generate')


def _worker_command():
    # A fixed trusted source directory, not a caller-selected executable/path.
    # Isolated Python ignores PYTHONPATH and user site packages. The credential,
    # prompt and evidence travel only through bounded stdin, not args or env.
    return [sys.executable, '-I', '-B', '-c',
            'import sys, signal, time\n'
            'if len(sys.argv) > 2:\n'
            '    remaining = float(sys.argv[3]) - time.monotonic()\n'
            '    if remaining <= 0: sys.exit(1)\n'
            '    signal.setitimer(signal.ITIMER_REAL, remaining)\n'
            'sys.path.insert(0, sys.argv[1])\n'
            'import profile_https; profile_https._worker_main(*sys.argv[2:])',
            str(Path(__file__).resolve().parent)]


def stage_draft(task, data):
    if 'options' in data:
        adapter.fields(data, ('options', 'input'), reason='semantic_diagnostic_invalid')
        return semantic.draft(task, data['input'], data['options'])
    return semantic.draft(task, data)


def stage_connection(task, data):
    record = semantic.model_record(task, data.get('options', semantic.DEFAULTS))
    return CONNECTIONS[record['connection']]


def semantic_dispatch(task, data, draft, credential, *, count):
    """Run the fixed stage contract through the existing provider worker."""
    _check(type(credential) is BoundCredential and draft == stage_draft(task, data))
    connection = stage_connection(task, data)
    _secret(credential.secret, connection)
    request = adapter.canonical({
        'intent': dict(contract=semantic.CONTRACT, task=task, data=data, digest=draft.sha256),
        'phase': 'semantic-count' if count else 'semantic-generate', 'credential': credential.secret.value,
        **({'project': credential.project} if credential.project is not None else {}),
    })
    return _run_worker(request, COUNT_RESPONSE_MAX if count else adapter.MAX_RESPONSE,
                       deadline=SEMANTIC_COUNT_DEADLINE if count else SEMANTIC_GENERATION_DEADLINE)


def verify_connection(connection, credential):
    """Return the listed model IDs, or None if verification failed."""
    request = adapter.canonical(dict(intent=dict(connection=connection.id), phase='verify',
                                     credential=credential.secret.value,
                                     **({'project': credential.project} if credential.project else {})))
    status, raw = _run_worker(request, VERIFY_RESPONSE_MAX, deadline=VERIFY_DEADLINE)
    if status != 200:
        return None
    data = adapter.decode(raw, VERIFY_RESPONSE_MAX)
    if type(data) is not dict or type(data.get('data')) is not list:
        return None
    return {row['id'] for row in data['data'] if type(row) is dict and type(row.get('id')) is str}


def _run_worker(raw, cap, *, deadline=None):
    owner_fd = provider_owner_fd.get()
    expires = provider_dispatch_deadline.get()
    if owner_fd is None or (expires is not None and time.monotonic() >= expires):
        raise ProviderNotReached('provider_unavailable')
    _check(type(raw) is bytes and 0 < len(raw) <= MAX_ENVELOPE and
           cap in (COUNT_RESPONSE_MAX, adapter.MAX_RESPONSE, embeddings.MAX_RESPONSE + 129, VERIFY_RESPONSE_MAX))
    timeout = deadline if deadline is not None else (GENERATION_DEADLINE if cap == adapter.MAX_RESPONSE else WORKER_DEADLINE)
    command = _worker_command()
    if expires is not None:
        termination = provider_termination_deadline.get()
        _check(termination is not None and termination >= expires)
        command.extend((str(expires), str(termination)))
    try:
        # subprocess.run kills and waits for the child on TimeoutExpired. No
        # retry; timeout after a dispatch remains an uncertain obligation.
        # The child retains the same exclusive lock if the parent is killed.
        # No database descriptors are passed. The child has its own alarm.
        result = subprocess.run(command, input=raw, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env={'LANG': 'C.UTF-8'}, close_fds=True,
            timeout=timeout, check=False, pass_fds=(owner_fd,))
        _check(result.returncode == 0 and 4 <= len(result.stdout) <= cap + 4)
        if result.stdout == NOT_TRANSMITTED:
            raise ProviderNotReached('provider_unavailable')
        status = struct.unpack('!I', result.stdout[:4])[0]
        body = result.stdout[4:]
        _check(200 <= status <= 599 and (bool(body) if status == 200 else not body))
        return status, body
    except ProviderNotReached:
        raise
    except Exception:
        raise TransportUnavailable('provider_response_unconfirmed') from None


def _worker_request(raw):
    """Independently rebuild the exact bounded request before touching TLS."""
    try:
        req = adapter.decode(raw, MAX_ENVELOPE)
        _check(type(req) is dict and set(req) - {'project'} == {'intent', 'phase', 'credential'} and
               adapter.canonical(req) == raw and req['phase'] in ('count', 'generate', 'embedding', 'semantic-count', 'semantic-generate', 'verify'))
        project = req.get('project')
        _check('project' not in req or (isinstance(project, str) and embeddings.PROJECT_ID.fullmatch(project)))
        project_arg = () if project is None else (project,)
        item = req['intent']
        if req['phase'] == 'verify':
            _check(type(item) is dict and set(item) == {'connection'})
            connection = CONNECTIONS[item['connection']]
            _check(connection.verify_path is not None and (project is None or connection == DEFAULT))
            secret = ProviderSecret(req['credential'])
            _secret(secret, connection)
            return secret, connection.verify_path, None, VERIFY_RESPONSE_MAX, project, connection
        if req['phase'] == 'embedding':
            _check(project is None)
            _check(type(item) is dict and set(item)=={'contract','config','inputs','identity'}
                   and item['contract']==embeddings.CONTRACT and type(item['inputs']) is list
                   and all(type(row) is list for row in item['inputs']))
            request = embeddings.Request(embeddings.EmbeddingConfig(**item['config']),
                                         tuple(tuple(row) for row in item['inputs']))
            _check(request.identity==item['identity'])
            secret = ProviderSecret(req['credential'])
            _secret(secret)
            exchange = (secret, embeddings.PATH, request.body, embeddings.MAX_RESPONSE)
            return exchange if request.config.project is None else (*exchange, request.config.project)
        if type(item) is dict and item.get('contract') == semantic.CONTRACT:
            _check(set(item) == {'contract', 'task', 'data', 'digest'}
                   and req['phase'] in ('semantic-count', 'semantic-generate'))
            draft = stage_draft(item['task'], item['data'])
            _check(draft.sha256 == item['digest'])
            secret = ProviderSecret(req['credential'])
            connection = stage_connection(item['task'], item['data'])
            _secret(secret, connection)
            if req['phase'] == 'semantic-count':
                counted = ep.FORMATS[connection.contract].count_body(draft)
                return secret, connection.count_path, counted, COUNT_RESPONSE_MAX, *project_arg
            args = (secret, connection.generate_path, draft.body, adapter.MAX_RESPONSE, *project_arg)
            return args
        _check(req['phase'] in ('count', 'generate'))
        _check(type(item) is dict and set(item) == {'contract', 'plan', 'question', 'evidence', 'request_id', 'binding'}
               and item['contract'] == CONTRACT)
        plan = _restore_plan(item['plan'])
        bound = _rebuild(plan, item['question'], item['evidence'], item['request_id'])
        _check(item['binding'] == asdict(bound.binding))
        secret = ProviderSecret(req['credential'])
        connection = CONNECTIONS[plan.connection]
        _secret(secret, connection)
        if req['phase'] == 'count':
            return secret, connection.count_path, bound.count_bytes, COUNT_RESPONSE_MAX, *project_arg
        args = (secret, connection.generate_path, bound.draft.body, adapter.MAX_RESPONSE, *project_arg)
        return args
    except Exception:
        raise TransportUnavailable('provider_request_refused') from None


def _exchange(secret, path, body, cap, project=None, connection=DEFAULT):
    """Worker-only fixed-origin exchange; caller must pass _worker_request output.

    Legacy wire is intentionally unchanged. TLS/header checks follow that
    reviewed implementation; the process supervisor additionally bounds DNS
    and blocking headers. No SDK, redirects, proxy, logging or retry.
    """
    _check(CONNECTIONS.get(connection.id) == connection)
    _check((path, cap) in ((connection.count_path, COUNT_RESPONSE_MAX),
                           (connection.generate_path, adapter.MAX_RESPONSE),
                           (connection.verify_path, VERIFY_RESPONSE_MAX)) and path is not None
           or (connection == DEFAULT and (path, cap)==(embeddings.PATH, embeddings.MAX_RESPONSE)))
    _check(project is None or embeddings.PROJECT_ID.fullmatch(project))
    _check(connection == DEFAULT)
    headers = {'Authorization':'Bearer ' + secret.value}
    if project is not None:
        headers['OpenAI-Project'] = project
    conn = response = None
    generation = path == connection.generate_path
    deadline = time.monotonic() + (GENERATION_DEADLINE if generation else DEADLINE)
    def check_time():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportUnavailable('provider_response_unconfirmed')
        if conn is not None and conn.sock is not None:
            conn.sock.settimeout(remaining if generation else min(IO_TIMEOUT, remaining))
    try:
        conn = http.client.HTTPSConnection(connection.host, 443, timeout=CONNECT_TIMEOUT, context=_tls_context())
        conn.set_debuglevel(0)
        try:
            conn.connect()
            check_time()
        except (OSError, TransportUnavailable):
            # DNS, TCP and TLS happen here, before http.client writes the POST.
            raise ProviderNotReached('provider_unavailable') from None
        _check_dispatch_cutoff()
        conn.request('GET' if path == connection.verify_path else 'POST', path, body=body, headers={
            **headers, 'Content-Type': 'application/json',
            'Accept': 'application/json', 'Accept-Encoding': 'identity', 'Connection': 'close',
            'User-Agent': 'KnowledgeAssistant/profile-wire-candidate'})
        check_time(); response = conn.getresponse(); check_time()
        status = response.status
        _check(type(status) is int and 200 <= status <= 599)
        if status != 200:
            return status, b''
        content_type = _header(response, 'content-type')
        encoding = _header(response, 'content-encoding')
        length = _header(response, 'content-length')
        transfer = _header(response, 'transfer-encoding')
        _check(content_type is not None and content_type.split(';', 1)[0].strip().lower() == 'application/json'
               and (encoding is None or encoding.lower() == 'identity')
               and (transfer is None or (transfer.lower() == 'chunked' and length is None)))
        expected = None
        if length is not None:
            _check(re.fullmatch(r'[0-9]{1,10}', length) is not None and 1 <= int(length) <= cap)
            expected = int(length)
        out = bytearray()
        while True:
            check_time()
            piece = response.read1(min(65536, cap + 1 - len(out)))
            if not piece:
                break
            out.extend(piece)
            _check(len(out) <= cap)
        check_time()
        _check(bool(out) and (expected is None or expected == len(out)))
        if path == embeddings.PATH:
            ids = [v.strip(' \t') for k,v in response.getheaders() if k.lower()=='x-request-id']
            _check(len(ids)==1 and embeddings.valid_receipt(ids[0]))
            return status, ids[0].encode('ascii') + b'\n' + bytes(out)
        return status, bytes(out)
    except ProviderNotReached:
        raise
    except Exception:
        raise TransportUnavailable('provider_response_unconfirmed') from None
    finally:
        if response is not None:
            try: response.close()
            except Exception: pass
        if conn is not None:
            try: conn.close()
            except Exception: pass


def _check_dispatch_cutoff():
    cutoff = provider_dispatch_deadline.get()
    if cutoff is not None and time.monotonic() >= cutoff:
        raise ProviderNotReached('provider_unavailable')


def _worker_main(dispatch_at=None, terminate_at=None):
    # The independent alarm also bounds an orphaned hosted provider process.
    # The pre-POST cutoff leaves the remaining time for settlement.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    if dispatch_at is not None:
        dispatch_at, terminate_at = float(dispatch_at), float(terminate_at)
        _check(0 < dispatch_at <= terminate_at)

    def arm(seconds):
        remaining = seconds if terminate_at is None else min(seconds, terminate_at - time.monotonic())
        _check(remaining > 0)
        signal.setitimer(signal.ITIMER_REAL, remaining)

    arm(GENERATION_DEADLINE)
    token = provider_dispatch_deadline.set(dispatch_at)
    try:
        raw = sys.stdin.buffer.read(MAX_ENVELOPE + 1)
        request = _worker_request(raw)
        phase = adapter.decode(raw, MAX_ENVELOPE)['phase']
        if phase == 'verify':
            arm(VERIFY_DEADLINE)
        elif phase == 'semantic-count':
            arm(SEMANTIC_COUNT_DEADLINE)
        elif phase == 'semantic-generate':
            arm(SEMANTIC_GENERATION_DEADLINE)
        elif phase != 'generate':
            arm(DEADLINE)
        try:
            status, result = _exchange(*request)
            frame = struct.pack('!I', status) + result
        except ProviderNotReached:
            frame = NOT_TRANSMITTED
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()
    except Exception:
        # Never print raw request, response, key or exception.
        raise SystemExit(1) from None
    finally:
        provider_dispatch_deadline.reset(token)
        signal.setitimer(signal.ITIMER_REAL, 0)
