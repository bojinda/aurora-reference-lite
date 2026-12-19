"""Compare exact captured loopback wire bodies with either tokenizer."""
from array import array
from hashlib import sha256
import json
from pathlib import Path
import sys

from openai_embeddings import load_tokenizer

vocabulary, capture = map(Path, sys.argv[1:])
tokenizer=load_tokenizer(vocabulary)
result=[]
for path, body in json.loads(capture.read_bytes()):
    assert path in ('/v1/embeddings','/v1/responses','/v1/responses/input_tokens')
    ids=tokenizer.encode_ordinary(body)
    data=array('I',ids)
    if sys.byteorder!='little':
        data.byteswap()
    row=dict(path=path,body_sha256=sha256(body.encode()).hexdigest(),
             text_tokens=len(ids), text_token_sha256=sha256(data.tobytes()).hexdigest())
    request=json.loads(body)
    if path=='/v1/embeddings':
        row['native_embedding_item_tokens']=[len(item) for item in request['input']]
    result.append(row)
assert sum(row['path']=='/v1/responses' for row in result)==2
assert sum(row['path']=='/v1/responses/input_tokens' for row in result)==2
print(json.dumps(result,sort_keys=True,indent=2))
