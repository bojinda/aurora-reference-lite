"""Versioned, private administrator model drafts. No transport or activation.

The provider owner serializes all writes with the accounting/credential mutex.
A saved model revision is not an approved billing contract. The fixed Sol
qualification and historical ledger keep their original profile and rate ID.
"""
from __future__ import annotations

from hashlib import sha256
import os
import re
import secrets

import openai_adapter as adapter
from provider_connections import DEFAULT, CONNECTIONS
from usage_ledger import Refused, LedgerUnavailable, Units, Rates, MAX_MONEY

NAME = 'model-catalogue.json'
CONNECTION = DEFAULT.id
CONTRACT = DEFAULT.contract
MAX_RECORDS = 128
MAX_BYTES = 256_000
EFFORTS = ('none','low','medium','high','xhigh','max')
MODES = ('standard','advanced')
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z')
HEX = re.compile(r'[0-9a-f]{64}\Z')
FIELDS = ('name','model','input_per_million','output_per_million',
          'max_input_tokens','max_output_tokens','efforts','price_checked')
PRESET_DATE = '2026-12-01'


def exact(obj, keys):
    if type(obj) is not dict or set(obj) != set(keys):
        raise Refused('invalid_model_draft')


def model_fields(raw):
    exact(raw,FIELDS)
    try:
        name=adapter.text(raw['name'],100,'invalid_model_draft')
        if name != name.strip() or any(ord(c)<32 or ord(c)==127 for c in name) or re.search(r'sk-[A-Za-z0-9_-]{16,}',name):raise ValueError
        model=raw['model']
        if type(model) is not str or MODEL_ID.fullmatch(model) is None or model.startswith('sk-'):raise ValueError
        # Prices are ordinary uncached short-context USD per million tokens,
        # expressed as integer micro-USD. Zero-cost cloud models are not supported.
        for k in ('input_per_million','output_per_million'):
            adapter.integer(raw[k],1,MAX_MONEY,'invalid_model_draft')
        adapter.integer(raw['max_input_tokens'],1,adapter.MAX_INPUT,'invalid_model_draft')
        adapter.integer(raw['max_output_tokens'],16,adapter.MAX_OUTPUT,'invalid_model_draft')
        efforts=raw['efforts']
        if type(efforts) is not list or not efforts or not all(type(e) is str and e in EFFORTS for e in efforts) or len(set(efforts))!=len(efforts):raise ValueError
        if model in ('gpt-6.2-sol','gpt-6.2-astra') and 'none' in efforts:raise ValueError
        adapter.day(raw['price_checked'])
        # Canonical order prevents distinct identities for the same supported efforts.
        values={**raw,'efforts':[e for e in EFFORTS if e in efforts]}
        Rates('draft',values['input_per_million'],values['output_per_million'],0).cost(Units(values['max_input_tokens'],values['max_output_tokens']))
        return values
    except (ValueError,TypeError,KeyError,RecursionError):
        raise Refused('invalid_model_draft') from None


def record(raw, source='custom', connection=DEFAULT):
    values=model_fields(raw)
    if source not in ('preset','custom'):raise Refused('invalid_model_draft')
    body={**values,'connection':connection.id,'contract':connection.contract,'source':source}
    identity=sha256(adapter.canonical(body)).hexdigest()
    return {**body,'id':identity,'rate_version':connection.rate_prefix+identity}


def preset_records():
    return [record({'name':name,'model':model,'input_per_million':inp,
        'output_per_million':out,'max_input_tokens':16000,'max_output_tokens':2048,
        'efforts':list(EFFORTS if none else EFFORTS[1:]),'price_checked':PRESET_DATE},'preset')
        for name,model,inp,out,none in (
        ('GPT-6 Luna','gpt-6-luna',100000,500000,True),
        ('GPT-6.1 Terra','gpt-6.1-terra',1000000,5000000,True),
        ('GPT-6.2 Sol','gpt-6.2-sol',2000000,10000000,False),
        ('GPT-6.2 Astra','gpt-6.2-astra',8000000,40000000,False))]


def _sol_output_record():
    """Retain the earlier reviewed record and its accounting identity."""
    sol = next(item for item in preset_records() if item['model'] == 'gpt-6.2-sol')
    settings = {key: sol[key] for key in FIELDS}
    settings.update(name='GPT-6.2 Sol (8,192 output)', max_output_tokens=8192,
                    efforts=['medium', 'high'], price_checked='2026-12-03')
    return record(settings, 'custom')


def quality_sol_record():
    previous = _sol_output_record()
    settings = {key: previous[key] for key in FIELDS}
    return record(dict(settings, name="GPT-6.2 Sol (32,768 input / 8,192 output)", max_input_tokens=32768),
                  "custom")


def qualified_models():
    luna, _, sol, _ = preset_records()
    return ((luna, ('answer','protection','refinement')), (sol, ('answer',)),
            (_sol_output_record(), ('answer',)),
            (quality_sol_record(), ('answer','protection','refinement')))


def stage_models(stage):
    return [record for record, capabilities in qualified_models() if stage in capabilities]


def executable_records():
    return [record for record, stages in qualified_models()]


def answer_connection(state):
    return DEFAULT


def initial():
    records=preset_records()
    return {'schema':1,'revision':1,'models':records,
        'assignments':{'standard':{'id':records[2]['id'],'effort':'low'},'advanced':None}}


def assignments(raw, models):
    exact(raw,MODES)
    by_id={m['id']:m for m in models}
    result={}
    for mode in MODES:
        item=raw[mode]
        if item is None:result[mode]=None;continue
        exact(item,('id','effort'))
        rid,effort=item['id'],item['effort']
        if type(rid) is not str or rid not in by_id or type(effort) is not str or effort not in by_id[rid]['efforts']:
            raise Refused('invalid_model_assignment')
        if mode != 'standard' and by_id[rid]['connection'] != CONNECTION:
            raise Refused('invalid_model_assignment')
        result[mode]={'id':rid,'effort':effort}
    return result


def validate(state):
    try:
        exact(state,('schema','revision','models','assignments','archived') if 'archived' in state else ('schema','revision','models','assignments'))
        if type(state['schema']) is not int or state['schema']!=1:raise ValueError
        adapter.integer(state['revision'],1,2**53-1,'invalid_model_catalogue')
        items=state['models']
        if type(items) is not list or not 4<=len(items)<=MAX_RECORDS:raise ValueError
        seen=set(); presets={p['id']:p for p in preset_records()}
        for item in items:
            if type(item) is not dict:raise ValueError
            expected = record({k:item[k] for k in FIELDS},item['source'])
            if item!=expected or item['id'] in seen:raise ValueError
            if item['source']=='preset' and presets.get(item['id'])!=item:raise ValueError
            seen.add(item['id'])
        if not set(presets)<=seen:raise ValueError
        if assignments(state['assignments'],items)!=state['assignments']:raise ValueError
        archived = state.get('archived', [])
        assigned = {choice['id'] for choice in state['assignments'].values() if choice}
        if type(archived) is not list or any(type(identity) is not str or identity not in seen or identity in assigned
                                             for identity in archived) or len(set(archived)) != len(archived):
            raise ValueError
        return state
    except (ValueError,TypeError,KeyError,RecursionError):
        raise LedgerUnavailable('model catalogue invalid') from None


def encoded(state):
    raw=adapter.canonical(validate(state))
    if len(raw)>MAX_BYTES:raise LedgerUnavailable('model catalogue too large')
    return raw


def initialize(directory):
    """Explicit first install, under the existing exclusive owner lock."""
    from live_execution import private_dir
    from provider_service import _write_new
    _write_new(private_dir(directory),NAME,encoded(initial()))
    return load(directory)


def compatible_catalogue(state):
    """Read only OpenAI drafts. Retired assignments must be cleared on the predecessor."""
    if not isinstance(state, dict) or not isinstance(state.get('models'), list):
        return validate(state)
    retired = {item['id'] for item in state['models']
               if isinstance(item, dict) and item.get('connection') in ('anthropic-default', 'ollama-default')}
    if retired:
        if any(choice and choice.get('id') in retired for choice in state['assignments'].values()):
            raise Refused('retired_provider_assignment')
        state = {**state, 'models': [item for item in state['models'] if item['id'] not in retired]}
        if 'archived' in state:
            state['archived'] = [identity for identity in state['archived'] if identity not in retired]
    return validate(state)


def load(directory):
    from provider_service import _read_private
    try:return compatible_catalogue(adapter.decode(_read_private(directory,NAME,MAX_BYTES),MAX_BYTES))
    except Refused:raise
    except (ValueError,TypeError,KeyError,RecursionError):
        raise LedgerUnavailable('model catalogue invalid') from None


def _current(directory, revision):
    state=load(directory)
    if type(revision) is not int or revision!=state['revision']:raise Refused('stale_model_catalogue')
    return state


def _save(directory, before, after):
    from live_execution import private_dir
    from provider_service import _write_new
    directory=private_dir(directory)
    after={**after,'revision':before['revision']+1}
    raw=encoded(after)
    tmp='.model-catalogue-stage-'+secrets.token_hex(16)
    try:
        _write_new(directory,tmp,raw)
        if load(directory)!=before:raise Refused('stale_model_catalogue')
        # Existing file is safe and has been read twice; only owner may write.
        os.replace(directory/tmp,directory/NAME)
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:os.fsync(fd)
        finally:os.close(fd)
    except OSError:raise LedgerUnavailable('model catalogue save unconfirmed') from None
    finally:
        if (directory/tmp).exists():(directory/tmp).unlink()
    if load(directory)!=after:raise LedgerUnavailable('model catalogue save unconfirmed')
    return after


def draft_revision(raw, records):
    draft = record(raw)
    # Preserve the identity of a built-in revision when every editable field matches.
    # Only records already validated by this catalogue can supply that identity.
    return next((item for item in records if item['source'] == 'preset' and item['connection']==draft['connection']
                 and all(item[key] == draft[key] for key in FIELDS)), draft)


def add(directory, revision, raw):
    state = _current(directory, revision)
    new = draft_revision(raw, state['models'])
    if new['id'] in state.get('archived', []):
        return _save(directory,state,{**state,'archived':[identity for identity in state['archived'] if identity!=new['id']]})
    if any(m['id']==new['id'] for m in state['models']):return state
    if len(state['models'])>=MAX_RECORDS:raise Refused('model_catalogue_full')
    return _save(directory,state,{**state,'models':state['models']+[new]})


def archive(directory, revision, identity, *, available=(), replacement=None):
    state = _current(directory, revision)
    records = state['models'] + [item for item in available
                                if item['id'] == identity and item not in state['models']]
    current = next((item for item in records if item['id'] == identity), None)
    if current is None or current['connection']!=CONNECTION or any(
            choice and choice['id'] == identity for choice in state['assignments'].values()):
        raise Refused('model_in_use')
    archived = state.get('archived', [])
    if identity in archived:
        if replacement is not None:
            raise Refused('invalid_model_draft')
        return state
    if replacement is not None:
        fields = model_fields(replacement)
        if fields == {key: current[key] for key in FIELDS}:
            return state
        revised = draft_revision(fields, records)
        if revised['id'] in archived:
            archived = [item for item in archived if item != revised['id']]
        elif any(item['id'] == revised['id'] for item in (*records, *available)):
            raise Refused('invalid_model_draft')
        else:
            records.insert(records.index(current), revised)
    if len(records) > MAX_RECORDS:
        raise Refused('model_catalogue_full')
    return _save(directory, state, {**state, 'archived': [*archived, identity], 'models': records})


def assign(directory, revision, raw, *, available=()):
    state = _current(directory, revision)
    exact(raw, MODES)
    choices = [choice.get('id') for choice in raw.values() if type(choice) is dict]
    if any(identity in state.get('archived', []) for identity in choices):
        raise Refused('invalid_model_assignment')
    records = state['models'] + [item for item in available
                                if item['id'] in choices and item not in state['models']]
    if len(records) > MAX_RECORDS:
        raise Refused('model_catalogue_full')
    values = assignments(raw, records)
    if records == state['models'] and values == state['assignments']:
        return state
    return _save(directory, state, {**state, 'models': records, 'assignments': values})


def planned_config(state):
    """Build exact offline request profiles; NOT permission to enable transport.

    Custom record rates and capabilities remain administrator claims pending
    independent compatibility and pricing qualification. Only a later reviewed
    activation path may bind these profiles to live ledger limits.
    """
    state=validate(state); by_id={m['id']:m for m in state['models']}
    profiles=[]
    for mode in MODES:
        choice=state['assignments'][mode]
        if choice is None:profiles.append(None);continue
        m=by_id[choice['id']]
        profiles.append(adapter.Profile(model=m['model'],rate_version=m['rate_version'],
            input_per_million=m['input_per_million'],output_per_million=m['output_per_million'],
            max_input_tokens=m['max_input_tokens'],max_output_tokens=m['max_output_tokens'],
            reasoning_effort=choice['effort']))
    return adapter.DraftConfig(*profiles)
