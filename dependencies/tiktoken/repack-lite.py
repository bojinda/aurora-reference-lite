#!/usr/bin/env python3
"""Produce the Lite wheel with optional remote loading and unchanged payload bytes."""
import argparse
from base64 import urlsafe_b64encode
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
from zipfile import ZipFile, ZipInfo

BASE = 'tiktoken-0.12.0+aurora.1'
LITE = BASE + '.lite'
REQUESTS = b'Requires-Dist: requests>=2.26.0'
REMOTE = b'Provides-Extra: remote\n' + REQUESTS + b'; extra == "remote"'


def repack(source, output, expected):
    data = source.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError(f'Unexpected base wheel: {source.name}')
    old_dist = BASE + '.dist-info/'
    new_dist = LITE + '.dist-info/'
    with ZipFile(BytesIO(data)) as wheel:
        files = {name.replace(old_dist, new_dist, 1) if name.startswith(old_dist) else name: wheel.read(name)
                 for name in wheel.namelist() if not name.endswith("/") and name != old_dist + 'RECORD'}
    metadata_path = new_dist + 'METADATA'
    headers, body = files[metadata_path].split(b'\n\n', 1)
    version = b'Version: ' + BASE.removeprefix('tiktoken-').encode()
    if headers.splitlines().count(REQUESTS) != 1 or headers.splitlines().count(version) != 1:
        raise ValueError(f'Unexpected dependency metadata: {source.name}')
    headers = headers.replace(version + b'\n', version + b'.lite\n', 1)
    files[metadata_path] = headers.replace(REQUESTS, REMOTE, 1) + b'\n\n' + body

    record = StringIO()
    writer = csv.writer(record, lineterminator='\n')
    for name, content in sorted(files.items()):
        digest = urlsafe_b64encode(sha256(content).digest()).rstrip(b'=').decode()
        writer.writerow((name, 'sha256=' + digest, len(content)))
    writer.writerow((new_dist + 'RECORD', '', ''))
    files[new_dist + 'RECORD'] = record.getvalue().encode()

    destination = output / source.name.replace(BASE, LITE, 1)
    with ZipFile(destination, 'w') as wheel:
        for name, content in sorted(files.items()):
            member = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            member.external_attr = 0o100644 << 16
            wheel.writestr(member, content)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base_wheels', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    provenance = json.loads(Path(__file__).with_name('provenance.json').read_bytes())
    args.output.mkdir(parents=True, exist_ok=True)
    for filename, checksum in provenance['reproducible_wheels_sha256'].items():
        repack(args.base_wheels / filename, args.output, checksum)
