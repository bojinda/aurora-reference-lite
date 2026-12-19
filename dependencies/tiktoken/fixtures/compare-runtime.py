"""Exercise the qualified CL100K runtime and actual Aurora serializers offline."""
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from importlib import metadata, util
from array import array
import argparse
import json
import random
import sys

from document_jobs import Queue
from embedding_index import Publication, Store
from hybrid_retrieval import retrieve
from migration_transfer import unpack
from openai_adapter import DraftConfig, Profile, build_request, qualify_input, canonical
from openai_embeddings import EmbeddingConfig, load_tokenizer, tokenize, batches
from answer_policy import AnswerPolicy
from execution_profile import FORMATS
from provider_connections import DEFAULT
import profile_https
import semantic_diagnostics as semantic
from tiktoken import Encoding

def stable_token_hash(encoder, text):
    ids = encoder.encode_ordinary(text)
    payload = array('I', ids)
    if sys.byteorder != 'little':
        payload.byteswap()
    assert payload.itemsize == 4
    return sha256(payload.tobytes()).hexdigest(), len(ids)

def unicode_corpus(encoder):
    scalars = [i for i in range(0x110000) if not 0xd800 <= i <= 0xdfff]
    blocks = []
    for start in range(0, len(scalars), 521):
        segment = scalars[start:start+521]
        text = ''.join(map(chr,segment))
        # Both natural adjacency and explicit letter, digit, punctuation,
        # line-break and whitespace boundaries exercise the real pattern.
        contexts = (text, ''.join(f'a{chr(i)}9\r\n' if i%2 else
                                   f'\u2009{chr(i)}!Z\t' for i in segment))
        blocks.extend(stable_token_hash(encoder, value) for value in contexts)
    generator = random.Random(3167)
    for i in range(2048):
        text = ''.join(chr(scalars[generator.randrange(len(scalars))]) for _ in range(7 + i%80))
        value = f"'RΣ أو が ß \n\t{str(i)}{text}\r\n" + (text[::-1] if i%2 else "👩🏽‍🔧 ⁹")
        blocks.append(stable_token_hash(encoder,value))
    return {'scalar_values':len(scalars),'scalar_contexts':2,'mixed_cases':2048,'blocks':blocks}

def token_apis(encoder, candidate):
    special = Encoding(name='fictional-special', pat_str=encoder._pat_str,
                       mergeable_ranks=encoder._mergeable_ranks,
                       special_tokens={'<|mark.+|>':100260,'<|other[1]|>':100261})
    text = 'a<|mark.+|> 漢字'
    try:
        special.encode(text)
    except ValueError:
        pass
    else:
        raise AssertionError('Special-token refusal was lost')
    marked = special.encode(text,allowed_special={'<|mark.+|>'})
    ordinary = special.encode_ordinary(text)
    assert 100260 in marked and 100260 not in ordinary
    assert special.encode(text,disallowed_special=()) == ordinary
    assert special.encode_batch([text], disallowed_special=()) == [ordinary]
    assert special.encode_ordinary_batch([text]) == [ordinary]
    assert special.decode_bytes(marked) == text.encode()
    assert special.decode_single_token_bytes(100260) == b'<|mark.+|>'
    assert special.encode('a<|markZZ|>b') == special.encode_ordinary('a<|markZZ|>b')
    if candidate:
        import tiktoken._educational as educational
        for action in (
            lambda: educational.SimpleBytePairEncoding(pat_str='.',mergeable_ranks={b'a':0}),
            lambda: educational.bpe_train('aa',257,'.',visualise=None),
            lambda: special._encode_only_native_bpe(text),
        ):
            try:
                action()
            except ModuleNotFoundError as error:
                assert error.name=='regex' and 'regex-tools' in str(error)
            else:
                raise AssertionError('Expected explicit optional-extra diagnostic')
        assert util.find_spec('regex') is None and 'regex' not in sys.modules
    return {'marked':marked,'ordinary':ordinary,'batch':special.encode_ordinary_batch([text])}

def request_parity(encoder, backup):
    format = FORMATS[DEFAULT.contract]
    encoded = {}
    path = Path(backup)
    policy = AnswerPolicy(1,'Aurora fictional training', 'Use plain language and cite the reviewed handbook.')
    def record(name, draft):
        data = encoded[name] = {}
        for label, raw in (('generation',draft.body), ('count',format.count_body(draft))):
            ids = encoder.encode_ordinary(raw.decode('utf-8'))
            data[label]={'hash':sha256(raw).hexdigest(),'token_ids':ids}
        qualified = qualify_input(draft, request_sha256=draft.sha256, input_tokens=640)
        data['mock_reservation']={'input_count':qualified.bound.input_tokens,
                                  'max_cost_micro':qualified.max_cost_micro}
    question='How many comet rehearsal tokens does a new trainee receive?'
    with TemporaryDirectory() as directory:
        out = Path(directory)/'unpacked'
        unpack(path,out)
        data = out/'bundle'
        reader = Queue(data/'documents',data/'unused',request_only=True)
        try:
            publication,_ = Publication.current(reader)
            config = EmbeddingConfig('text-embedding-3-small','0'*64,project='proj_fictional_parity')
            store = Store(data/'indexes')
            index = store.read(publication,config)
            packed = next(iter(index.vectors.values()))
            def execute(task, payload, aliases, verified):
                records = verified()
                register = semantic.source_register(records)
                draft = profile_https.stage_draft(task,dict(options=semantic.DEFAULTS,input=dict(payload,**register)))
                record(task,draft)
                result = {key:[] for key in (*semantic.ROLE_FIELDS,*semantic.NOTE_FIELDS)} if task=='protection' else {'release':[]}
                return semantic.response(task, aliases, canonical(result).decode())
            work = dict(collections=['training'],selected='training',as_of='2026-12-15',selections=[],
                        context_revision='a'*64,dimensions={},question=question,evidence_budget=24)
            evidence = retrieve(reader,work,index,packed,evidence_budget=24,trace={},
                                semantic_passes=dict.fromkeys(('protection','refinement'),semantic.DEFAULTS),
                                semantic_run=execute)
            assert evidence['status']=='candidate_evidence'
            profile = Profile('gpt-6.2-sol','openai-fictional',2_500_000,50_000_000,32_768,512,'medium')
            answer = format.translate(build_request(DraftConfig(profile,None),'standard',question,evidence,
                                                    answer_policy=policy,compact_sources=True))
            record('answer',answer)
            inputs = [tokenize(encoder,question), *(tokenize(encoder,item['excerpt']) for item in evidence['evidence'])]
            encoded['embedding']=[{'body_sha256':sha256(r.body).hexdigest(),'admission':r.admission(),
                                    'token_ids':r.inputs} for r in batches(config,inputs)]
            encoded['retained_index']={'filename':store.path(publication.snapshot,config).name,'sha256':index.identity,
                                       'publication':publication.identity,'vector_identity':config.vector_identity}
        finally:
            reader.close()
    assert set(encoded)=={'protection','refinement','answer','embedding','retained_index'}
    return encoded

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('vocabulary',type=Path)
    parser.add_argument('backup',type=Path)
    parser.add_argument('--candidate',action='store_true')
    parser.add_argument('--request-only',action='store_true')
    args=parser.parse_args()
    if args.candidate:
        assert metadata.version('tiktoken')=='0.12.0+aurora.1.lite'
        assert not any(d.metadata['Name'].lower()=='regex' for d in metadata.distributions())
    else:
        assert metadata.version('tiktoken')=='0.12.0'
    encoder=load_tokenizer(args.vocabulary)
    result={'api':token_apis(encoder,args.candidate),'requests':request_parity(encoder,args.backup)}
    if not args.request_only:
        result['unicode']=unicode_corpus(encoder)
    print(json.dumps(result,sort_keys=True,separators=(',',':')))

if __name__=='__main__':
    main()
