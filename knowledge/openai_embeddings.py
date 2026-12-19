"""Typed, bounded OpenAI embedding requests and receipts."""
from array import array
import base64
from dataclasses import dataclass, asdict, field
from hashlib import sha256
import math
from pathlib import Path
import re
import sys
from threading import Lock

from openai_adapter import canonical, decode, require, AdapterError, HEX
from usage_ledger import Rates, Units

PATH = '/v1/embeddings'
CONTRACT = 'openai-embeddings-v1'
MAX_TOKENS = 8192  # both per input and aggregate for this application
MAX_ITEMS = 32
# Bound the token arrays and new work for one local indexing operation.
INDEX_TOKEN_LIMIT = 1_000_000
MAX_BODY = 128_000
MAX_RESPONSE = 550_000  # 32 * 3072 * 4 * 4/3 bytes plus bounded metadata
TOKENIZER_SHA = '223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7'
TOKENIZER_CONTRACT = 'verified-tiktoken-0.12.0-cl100k_base-' + TOKENIZER_SHA
PATTERN = (r"'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+"
           r"| ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s")
MODELS = {'text-embedding-3-small':(1536,20_000), 'text-embedding-3-large':(3072,130_000)}
PROJECT_ID = re.compile(r'proj_[A-Za-z0-9_-]{1,100}\Z')
ROUNDING = 'ceil-micro-usd-per-batch'
RECEIPT_ID = re.compile(r'[!-~]{1,128}\Z')


def valid_receipt(value):
    return type(value) is str and ',' not in value and RECEIPT_ID.fullmatch(value) is not None


def digest(value):
    return sha256(canonical(value)).hexdigest()


def load_tokenizer(path: Path):
    """Use a verified local asset. No registry lookup or remote download."""
    from importlib.metadata import version
    from tiktoken import Encoding
    from document_intake import read_file

    require(isinstance(path, Path), 'embedding_tokenizer_asset_required')
    raw = read_file(path.absolute(), 2_000_000)
    require(version('tiktoken') == '0.12.0+aurora.1.lite' and sha256(raw).hexdigest() == TOKENIZER_SHA,
            'embedding_tokenizer_changed')
    ranks = {base64.b64decode(token): int(rank)
             for token, rank in (line.split() for line in raw.splitlines())}
    return Encoding(name='cl100k_base', pat_str=PATTERN, special_tokens={}, mergeable_ranks=ranks)


@dataclass(frozen=True)
class EmbeddingConfig:
    model: str
    credential_revision: str
    model_epoch: int = 1
    project: str | None = None

    def __post_init__(self):
        require(type(self.model_epoch) is int and 1<=self.model_epoch<2**31,'invalid_embedding_model_epoch')
        require(type(self.model) is str and self.model in MODELS, 'embedding_model_unavailable')
        require(type(self.credential_revision) is str and HEX.fullmatch(self.credential_revision),
                'embedding_credential_changed')
        require(self.project is None or (type(self.project) is str and PROJECT_ID.fullmatch(self.project)),
                'invalid_embedding_project')

    @property
    def dimensions(self):
        return MODELS[self.model][0]

    @property
    def rates(self):
        return Rates('openai-embeddings-v1-'+self.model.rsplit('-',1)[-1], MODELS[self.model][1], 1, 0)

    @property
    def vector_identity(self):
        return digest(dict(contract=CONTRACT, model=self.model, dimensions=self.dimensions,
                           tokenizer=TOKENIZER_CONTRACT, epoch=self.model_epoch, encoding='float32-le'))


@dataclass(frozen=True, repr=False)
class Request:
    config: EmbeddingConfig
    inputs: tuple[tuple[int,...], ...] = field(repr=False)

    def __post_init__(self):
        require(type(self.inputs) is tuple and 1 <= len(self.inputs) <= MAX_ITEMS and
                all(type(row) is tuple and 1 <= len(row) <= MAX_TOKENS and
                    all(type(n) is int and 0 <= n < 100256 for n in row) for row in self.inputs)
                and self.tokens <= MAX_TOKENS, 'embedding_input_limit')
        require(len(self.body) <= MAX_BODY, 'embedding_body_limit')

    @property
    def tokens(self):
        return sum(map(len,self.inputs))

    @property
    def body(self):
        return canonical(dict(model=self.config.model,dimensions=self.config.dimensions,
                              encoding_format='base64',input=self.inputs))

    @property
    def identity(self):
        return digest(dict(contract=CONTRACT, vector=self.config.vector_identity,
                           credential=self.config.credential_revision, project=self.config.project,
                           body=sha256(self.body).hexdigest()))


    def admission(self):
        rates = self.config.rates
        return dict(request_sha256=self.identity, item_tokens=list(map(len, self.inputs)),
                    input_tokens=self.tokens, request_bytes=len(self.body), rates=asdict(rates),
                    rounding=ROUNDING, reserved_micro_usd=rates.cost(Units(self.tokens, 0, 0)))


def tokenize(tokenizer, text):
    require(type(text) is str and bool(text) and len(text.encode('utf-8')) <= MAX_BODY,
            'invalid_embedding_text')
    return tuple(tokenizer.encode_ordinary(text))


def batches(config, inputs):
    pending = []
    count = 0
    for tokens in inputs:
        if pending and (len(pending)==MAX_ITEMS or count+len(tokens)>MAX_TOKENS):
            yield Request(config,tuple(pending))
            pending,count = [],0
        pending.append(tokens)
        count += len(tokens)
    if pending:
        yield Request(config,tuple(pending))


def vector_bytes(raw, dimensions):
    require(type(raw) is bytes and len(raw)==dimensions*4,'embedding_dimensions')
    values = array('f')
    values.frombytes(raw)
    if sys.byteorder != 'little':
        values.byteswap()
    require(all(math.isfinite(x) for x in values) and math.hypot(*values)>0,'invalid_embedding_vector')
    return values


@dataclass(frozen=True, repr=False)
class Review:
    receipt: str
    tokens: int
    vectors: tuple[bytes,...] | None
    reason: str


def review(request, status, raw, receipt):
    """Preserve a validated meter even when vectors are unusable."""
    require(valid_receipt(receipt),
            'unconfirmed_embedding_usage')
    require(type(status) is int and status==200,'unconfirmed_embedding_usage')
    response = decode(raw,MAX_RESPONSE)
    require(type(response) is dict and response.get('model') == request.config.model,
            'unconfirmed_embedding_usage')
    usage = response.get('usage')
    require(type(usage) is dict and set(usage)=={'prompt_tokens','total_tokens'} and
            all(type(n) is int and 0 < n <= 300_000 for n in usage.values()) and
            usage['prompt_tokens']==usage['total_tokens'],'unconfirmed_embedding_usage')
    tokens = usage['total_tokens']
    if tokens != request.tokens:
        return Review(receipt,tokens,None,'embedding_meter_mismatch')
    try:
        require(set(response)=={'object','model','data','usage'} and response['object']=='list'
                and type(response['data']) is list and len(response['data'])==len(request.inputs),
                'invalid_embedding_response')
        ordered = {}
        for item in response['data']:
            require(type(item) is dict and set(item)=={'index','object','embedding'}
                    and item['object']=='embedding' and type(item['index']) is int
                    and 0<=item['index']<len(request.inputs) and item['index'] not in ordered
                    and type(item['embedding']) is str, 'invalid_embedding_index')
            raw = base64.b64decode(item['embedding'],validate=True)
            require(base64.b64encode(raw).decode('ascii')==item['embedding'],'invalid_embedding_encoding')
            vector_bytes(raw,request.config.dimensions)
            ordered[item['index']]=raw
        return Review(receipt,tokens,tuple(ordered[i] for i in range(len(ordered))),'ok')
    except (AdapterError,ValueError):
        return Review(receipt,tokens,None,'invalid_embedding_response')


class EmbeddingHTTPS:
    """One claimed call. Intended for the existing exclusive provider owner."""
    def __init__(self, request, credential):
        import profile_https as wire
        require(type(credential) is wire.BoundCredential and
                credential.revision==request.config.credential_revision,'embedding_credential_changed')
        wire._secret(credential.secret)
        self._wire = canonical(dict(phase='embedding',intent=dict(contract=CONTRACT,
            config=asdict(request.config), inputs=request.inputs, identity=request.identity),
            credential=credential.secret.value))
        self._identity = request.identity
        self._spent = False
        self._lock = Lock()

    def send(self, request):
        import profile_https as wire
        with self._lock:
            require(not self._spent and request.identity==self._identity,'embedding_request_changed')
            self._spent = True
            status,payload = wire._run_worker(self._wire,MAX_RESPONSE+129)
            receipt, separator, body = payload.partition(b'\n')
            require(separator and len(receipt)<=128,'unconfirmed_embedding_usage')
            return review(request,status,body,receipt.decode('ascii'))
