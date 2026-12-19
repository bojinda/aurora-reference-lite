"""Private derived vector index. The published catalogue owns all source text."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import os
import tempfile
import stat
from types import MappingProxyType

from catalogue import Catalogue
from document_intake import private_dir, read_file, sync_directory, workspace_state_lock
from openai_adapter import canonical, decode, require, HEX
from openai_embeddings import (EmbeddingConfig, INDEX_TOKEN_LIMIT, MAX_TOKENS, Review, batches,
                               digest, load_tokenizer, tokenize, vector_bytes)

LIMIT = 64 * 1024 * 1024
MANIFEST_LIMIT = 2_000_000
PASSAGE_LIMIT = 4096
EXCERPT = 'excerpt'
@dataclass(frozen=True)
class Publication:
    snapshot: str
    catalogue_digest: str
    collections: tuple[str, ...]
    rows: tuple[tuple[str,str], ...]  # (citation ID, exact excerpt hash)

    @classmethod
    def current(cls, reader):
        with workspace_state_lock(reader.root):
            history = reader._publications()
            require(bool(history),'embedding_publication_unknown')
            return cls._from_snapshot(reader, history[-1])

    @classmethod
    def retained(cls, reader, snapshot):
        with workspace_state_lock(reader.root):
            require(snapshot in reader._publications(),'embedding_publication_unknown')
            return cls._from_snapshot(reader, snapshot)

    @classmethod
    def _from_snapshot(cls, reader, snapshot):
        directory, manifest, sources, catalogue_digest = reader._published_snapshot(snapshot)
        require(reader._scope_policy(directory,manifest) is not None,'embedding_scope_unreviewed')
        cat = Catalogue(directory,catalogue_digest,allow_real=True)
        require(1 <= len(cat.passages) <= PASSAGE_LIMIT,'embedding_corpus_limit')
        require(set(sources)==set(cat._source_paths),'embedding_source_inventory')
        for revision in sources:
            reader._verify_original(directory,sources[revision])
            require(sources[revision]['text_sha256']==next(
                p.file_hash for p in cat.passages.values() if p.revision==revision),'embedding_source_inventory')
        rows = tuple(sorted((key,p.excerpt_hash) for key,p in cat.passages.items()))
        return cls(snapshot,catalogue_digest,tuple(sorted(cat.collections)),rows),cat

    @property
    def identity(self):
        return digest(dict(snapshot=self.snapshot,catalogue=self.catalogue_digest,collections=self.collections,rows=self.rows))


class Store:
    def __init__(self, directory: Path):
        self.directory = private_dir(directory)

    def path(self, snapshot, config, representation=EXCERPT):
        require(type(snapshot) is str and HEX.fullmatch(snapshot),'invalid_embedding_snapshot')
        require(representation == EXCERPT, 'invalid_document_representation')
        return self.directory / (snapshot + '-' + config.vector_identity + '.bin')

    def _read_bytes(self, publication, config, representation):
        path = self.path(publication.snapshot, config, representation)
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid()
                and not info.st_mode & 0o077 and info.st_nlink==1,'unsafe_embedding_index')
        return read_file(path,LIMIT)

    def verify_identity(self, publication, config, expected, representation=EXCERPT):
        require(sha256(self._read_bytes(publication, config, representation)).hexdigest()==expected,'embedding_index_changed')

    @staticmethod
    def _header(publication, config, body):
        header = dict(version=1, publication=publication.identity,
                      vector_config=config.vector_identity, vectors_sha256=sha256(body).hexdigest())
        return header

    def read(self, publication, config, *, representation=EXCERPT, prepared=None):
        rows = input_rows(publication, representation, prepared)
        raw = self._read_bytes(publication, config, representation)
        metadata, separator, body = raw.partition(b'\n')
        require(separator and len(metadata)<=MANIFEST_LIMIT,'invalid_embedding_index')
        header = decode(metadata,MANIFEST_LIMIT)
        stride = config.dimensions * 4
        require(len(body) == stride * len(rows), 'embedding_index_changed')
        expected = self._header(publication, config, body)
        require(header == expected and canonical(header) == metadata, 'embedding_index_changed')
        vectors, cache = {}, {}
        for ordinal, (key, input_hash) in enumerate(rows):
            packed = body[ordinal*stride:(ordinal+1)*stride]
            vector_bytes(packed, config.dimensions)
            vectors[key] = packed
            require(input_hash not in cache or cache[input_hash]==packed,'inconsistent_reused_vector')
            cache[input_hash]=packed
        return Index(publication,config,MappingProxyType(vectors),MappingProxyType(cache), sha256(raw).hexdigest(), representation)

    def install(self, reader, publication, config, vectors, *, representation=EXCERPT, prepared=None):
        rows = input_rows(publication, representation, prepared)
        require(set(vectors)=={key for key,_ in publication.rows},'embedding_index_incomplete')
        body = b''.join(vectors[key] for key,_ in publication.rows)
        for key, _ in rows:
            vector_bytes(vectors[key], config.dimensions)
        expected = self._header(publication, config, body)
        require(len(body) + len(canonical(expected)) + 1 <= LIMIT, 'embedding_index_limit')
        path = self.path(publication.snapshot, config, representation)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix='.index-', delete=False) as f:
                temporary = f.name
                f.write(canonical(expected)+b'\n'+body)
                f.flush()
                os.fsync(f.fileno())
            # Same state lock as publication. Work after provider calls, before the
            # one atomic install. Keeping the old index on disk supports reuse.
            with workspace_state_lock(reader.root):
                current,_ = Publication.current(reader)
                require(current==publication,'embedding_publication_changed')
                try:
                    old = self.read(publication, config, representation=representation, prepared=prepared)
                except FileNotFoundError:
                    os.replace(temporary,path)
                    temporary = None
                    sync_directory(self.directory)
                else:
                    require(old.vectors==vectors,'embedding_index_already_exists')
            return self.read(publication, config, representation=representation, prepared=prepared)
        finally:
            if temporary is not None:
                os.unlink(temporary)


@dataclass(frozen=True, repr=False)
class Index:
    publication: Publication
    config: object
    vectors: dict
    by_input: dict
    identity: str
    representation: str = EXCERPT


def input_rows(publication, representation, prepared):
    require(representation == EXCERPT and prepared is None, 'invalid_document_representation')
    return publication.rows


def plan_work(rows, catalogue, config, tokenizer, cache):
    pending = {}
    total = 0
    for citation, excerpt_hash in rows:
        if excerpt_hash not in cache and excerpt_hash not in pending:
            tokens = tokenize(tokenizer, catalogue.passages[citation].excerpt)
            require(1 <= len(tokens) <= MAX_TOKENS, 'embedding_input_limit')
            total += len(tokens)
            require(total <= INDEX_TOKEN_LIMIT, 'embedding_index_token_limit')
            pending[excerpt_hash] = tokens
    keys = tuple(pending)
    offset = 0
    work = []
    for request in batches(config, pending.values()):
        end = offset + len(request.inputs)
        work.append((keys[offset:end], request))
        offset = end
    return tuple(work)


def check_full_build(catalogue, tokenizer_path):
    """Check structural capacity without credentials, previous vectors or a ledger."""
    from embedding_ledger import INDEX_LIMIT

    require(1 <= len(catalogue.passages) <= PASSAGE_LIMIT, 'embedding_corpus_limit')
    rows = sorted((key, item.excerpt_hash) for key, item in catalogue.passages.items())
    config = EmbeddingConfig('text-embedding-3-small', '0' * 64)
    work = plan_work(rows, catalogue, config, load_tokenizer(tokenizer_path), {})
    require(len(work) <= INDEX_LIMIT, 'embedding_index_token_limit')


class Build:
    def __init__(self, reader, store, config, tokenizer_path, previous=None, *, representation=EXCERPT):
        tokenizer = load_tokenizer(tokenizer_path)
        self.reader,self.store,self.config = reader,store,config
        self.publication,cat = Publication.current(reader)
        self.representation = representation
        self.rows = input_rows(self.publication, representation, None)
        if previous is not None:
            retained, _ = Publication.retained(reader, previous)
            try:
                previous = store.read(retained, config, representation=representation)
            except FileNotFoundError:
                previous = None
        try:
            installed = store.read(self.publication, config, representation=representation)
        except FileNotFoundError:
            installed = previous
        source_cache = installed.by_input if installed is not None else {}
        self.cache = {key: source_cache[key] for _, key in self.rows if key in source_cache}
        self.work = plan_work(self.rows, cat, config, tokenizer, self.cache)
        self.reused_index = installed.identity if self.cache else None

    def accept(self, keys, result):
        require(type(result) is Review and result.vectors is not None and
                len(keys)==len(result.vectors),'embedding_batch_failed')
        for key,vector in zip(keys,result.vectors):
            vector_bytes(vector,self.config.dimensions)
            self.cache[key]=vector

    def install(self):
        return self.store.install(self.reader,self.publication,self.config,
                                  {key:self.cache[source] for key,source in self.rows},
                                  representation=self.representation)

