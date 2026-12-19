#!/usr/bin/env python3
"""Package the single-site staging release from reviewed sources and installed dependency files."""
import argparse
import base64
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo, is_zipfile

ROOT = Path(__file__).resolve().parents[1]
SLUG = 'aurora-reference'
LOCKS = ROOT / 'packaging/siteground'
CHUNKER_SHA = 'bf00222b815624d79f618426399fe2ff8beddc56b8cdb95cf774c0953d6b1ef8'
ARCHIVE_SUFFIX = re.compile(r'\.(?:whl|zip|egg|jar|tar|tgz|tbz2?|txz|gz|bz2|xz|zst|lz4|rar|7z|cab|a)$', re.I)
ARCHIVE_MAGIC = (b'\x1f\x8b', b'BZh', b'\xfd7zXZ\x00', b'\x28\xb5\x2f\xfd', b'\x04\x22\x4d\x18',
                 b'Rar!\x1a\x07', b'7z\xbc\xaf\x27\x1c', b'MSCF', b'!<arch>\n')
NATIVE_MODULE = 'tiktoken/_tiktoken'
TOKENIZER_SHA = '223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7'


def verified(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise SystemExit(f'Unexpected bytes for {path.name}')
    return data


def encoded(value):
    return json.dumps(value, sort_keys=True, indent=2).encode() + b'\n'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_installed(tree):
    """Validate pip's installed RECORDs and reject console wrappers."""
    require(not (tree / 'bin').exists(), 'Unexpected pip entry points')
    files = {}
    for path in sorted(tree.rglob('*')):
        require(not path.is_symlink() and (path.is_file() or path.is_dir()), f'Unexpected installed path {path}')
        if path.is_file():
            name = path.relative_to(tree).as_posix()
            require(not any(part.startswith('.') for part in Path(name).parts)
                    and path.suffix not in ('.pth', '.pyc', '.pyo')
                    and '__pycache__' not in path.parts, f'Unexpected installed file {name}')
            files[name] = path.read_bytes()
    records = sorted(name for name in files if name.endswith('.dist-info/RECORD'))
    seen = set()
    for record in records:
        rows = []
        for name, checksum, size in csv.reader(StringIO(files[record].decode())):
            require(name in files and name not in seen, f'Unexpected RECORD entry {name}')
            seen.add(name)
            if name == record:
                require(not checksum and not size, f'Unexpected self hash for {record}')
            else:
                hashed = base64.urlsafe_b64encode(sha256(files[name]).digest()).rstrip(b'=').decode()
                require(checksum == f'sha256={hashed}' and size == str(len(files[name])),
                        f'Installed RECORD mismatch for {name}')
            rows.append((name, checksum, size))
        out = StringIO()
        csv.writer(out, lineterminator='\n').writerows(sorted(rows))
        files[record] = out.getvalue().encode()
    require(seen == files.keys(), 'Installed RECORD inventory is incomplete')
    return files, len(records)


def stage(python, scratch, wheelhouse, lock, pins, versions):
    from backend_python import ABIS

    soabi = subprocess.check_output(
        [python, '-IB', '-c', 'import sysconfig; print(sysconfig.get_config_var("SOABI"))'], text=True).strip()
    require(soabi in ABIS, f'Unsupported build interpreter ABI {soabi}')
    folder = scratch / soabi
    folder.mkdir()
    tools = folder / 'tools'
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'PIP_CONFIG_FILE': os.devnull}
    subprocess.run([python, '-IB', '-m', 'venv', tools], env=env, check=True, capture_output=True)
    installed, report = folder / 'installed', folder / 'report.json'
    subprocess.run([tools / 'bin/python', '-IB', '-m', 'pip', '--isolated', '--disable-pip-version-check',
                    'install', '--no-index', '--no-cache-dir', '--only-binary=:all:', '--require-hashes',
                    '--no-compile', '--find-links', wheelhouse, '--target', installed, '--report', report,
                    '-r', lock], env=env, check=True)
    result = json.loads(report.read_bytes())
    selected = {}
    for item in result['install']:
        package = item['metadata']
        name = re.sub(r'[-_.]+', '-', package['name']).lower()
        origin = item['download_info']
        url = urlsplit(origin['url'])
        wheel = Path(unquote(url.path))
        require(url.scheme == 'file' and wheel.parent == wheelhouse, f'Nonlocal build input for {name}')
        require(origin['archive_info']['hashes']['sha256'] == pins[wheel.name], f'Unexpected wheel hash for {name}')
        require(name not in selected and package['version'] == versions[name], f'Unexpected version for {name}')
        selected[name] = {'version': versions[name], 'wheel': wheel.name, 'sha256': pins[wheel.name]}
    files, distributions = read_installed(installed)
    require(selected.keys() == versions.keys() and distributions == len(versions), 'Incomplete dependency install')
    extensions = [name for name in files if name.endswith('.so')]
    require(set(extensions) == {f'{NATIVE_MODULE}.{soabi}.so'}, 'Unexpected native files')
    return soabi, files, selected


def dependency_payload(args, dependencies):
    # Build-time only. Install the existing lock into scratch so pip validates
    # transitive requirements, tags and hashes before any file is distributed.
    import sys
    sys.path.insert(0, str(ROOT / 'knowledge'))
    from backend_python import ABIS

    pins = dict(line.split()[::-1] for line in (LOCKS / 'wheels.sha256').read_text().splitlines())
    tokenizer = ROOT / 'dependencies/tiktoken'
    trees, selections = {}, {}
    with TemporaryDirectory(prefix='aurora-dependency-build-') as temp:
        scratch = Path(temp).resolve()
        repacked = scratch / 'tiktoken'
        subprocess.run([sys.executable, '-IB', tokenizer / 'repack-lite.py',
                        tokenizer / 'wheels', repacked], check=True)
        wheel_dirs = [repacked, *args.wheels]
        wheelhouse = scratch / 'wheels'
        wheelhouse.mkdir()
        for name, checksum in pins.items():
            wheel = next((d / name for d in wheel_dirs if (d / name).is_file()), None)
            require(wheel is not None, f'Missing locked wheel {name}')
            (wheelhouse / name).write_bytes(verified(wheel, checksum))
        for python in args.python:
            abi, tree, selection = stage(python, scratch, wheelhouse, LOCKS / 'requirements.lock', pins,
                                            dependencies)
            trees[abi], selections[abi] = tree, selection
    require(trees.keys() == ABIS.keys(), 'Exactly the three supported ABIs are required')
    require({row['wheel'] for selection in selections.values() for row in selection.values()} == pins.keys(),
            'Pinned wheel inventory differs from the selected build inputs')

    first, *others = trees.values()
    common = {name: data for name, data in first.items() if all(tree.get(name) == data for tree in others)}
    files = {f'dependencies/common/{name}': data for name, data in common.items()}
    for abi, tree in trees.items():
        layer = {name: data for name, data in tree.items() if name not in common}
        require(all(name.endswith(('.so', '.dist-info/RECORD', '.dist-info/WHEEL')) for name in layer),
                f'Unexpected ABI-specific files in {abi}')
        files.update({f'dependencies/{abi}/{name}': data for name, data in layer.items()})

    upstream = json.loads((ROOT / 'licensing/upstream-provenance.json').read_bytes())
    files['dependency-provenance.json'] = encoded({
        'format': 'installed-site-packages-v1',
        'wheels_by_abi': selections,
        'omitted_console_wrappers': [],
        'upstream': {name: upstream[name] for name in dependencies},
        'tiktoken_lite': json.loads((tokenizer / 'lite-wheel-provenance.json').read_bytes()),
        'tiktoken_downstream': json.loads((ROOT / 'dependencies/tiktoken/provenance.json').read_bytes()),
    })
    for name in ('Cargo.lock', 'source.patch', 'crate-notices.json', 'wheel-notice-inventory.json'):
        files[f'tiktoken-source/{name}'] = (ROOT / 'dependencies/tiktoken' / name).read_bytes()
    return files


def build(args):
    plugin = Path('plugin') / SLUG
    files = {
        'LICENSE': (ROOT / 'LICENSE').read_bytes(),
        'NOTICE.txt': (ROOT / 'NOTICE.txt').read_bytes(),
        'tiktoken-LICENSE.txt': (ROOT / 'licensing/notices/python/tiktoken/LICENSE').read_bytes(),
    }
    backend = {}
    entries = (LOCKS / 'application-files.txt').read_text().splitlines()
    if len(set(entries)) != len(entries):
        raise SystemExit('Duplicate application package entry')
    for name in entries:
        path = Path(name)
        if name != path.as_posix() or path.is_absolute() or '..' in path.parts:
            raise SystemExit(f'Invalid application package entry: {name}')
        if path.is_relative_to(plugin) and path.suffix in ('.php', '.js', '.css', '.json', '.txt'):
            files[path.relative_to(plugin).as_posix()] = (ROOT / path).read_bytes()
        elif path.parent == Path('knowledge') and path.suffix == '.py':
            backend[name] = (ROOT / path).read_bytes()
        else:
            raise SystemExit(f'Unexpected application package entry: {name}')
    backend.update({
        'contract_chunker.py': verified(args.chunker, CHUNKER_SHA),
        'contract-chunker-LICENSE.txt': verified(args.chunker_license, '20b067f86de375aae6db0f283ab2e65de24d537733b89bd58432c101259d84cf'),
        'cl100k_base.tiktoken': verified(args.tokenizer, TOKENIZER_SHA),
        'knowledge/research-modes.json': files['resources/research-modes.json'],
        'requirements.lock': (LOCKS / 'requirements.lock').read_bytes(),
    })
    dependencies = dict(line.split()[0].split('==') for line in backend['requirements.lock'].decode().splitlines())
    backend.update(dependency_payload(args, dependencies))
    backend_files = {name: sha256(data).hexdigest() for name, data in backend.items()}
    php_files = {name: sha256(data).hexdigest() for name, data in files.items()}
    release_id = sha256(encoded({'plugin': php_files, 'backend': backend_files})).hexdigest()
    files['backend-release.php'] = (f"<?php\ndefined('ABSPATH') || exit;\n"
                                    f"define('TCRC_CA_BACKEND_RELEASE', '{release_id}');\n").encode()
    files.update({f'backend/{name}': data for name, data in backend.items()})
    files['backend/release.json'] = encoded({'release': release_id, 'files': backend_files,
                                             'dependencies': dependencies,
                                             'dependency_layout': 'installed-site-packages-v1'})
    with ZipFile(args.output, 'w') as archive:
        for name, data in sorted(files.items()):
            member = ZipInfo(f'{SLUG}/{name}', (2026, 1, 1, 0, 0, 0))
            member.external_attr = 0o100644 << 16
            archive.writestr(member, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(args.output) as archive:
        require(len(archive.namelist()) == len(files), 'Unexpected ZIP inventory')
        for name, expected in files.items():
            member = archive.getinfo(f'{SLUG}/{name}')
            data = archive.read(member)
            require(stat.S_ISREG(member.external_attr >> 16) and data == expected, f'Invalid ZIP entry: {name}')
            require(not ARCHIVE_SUFFIX.search(name) and not data.startswith(ARCHIVE_MAGIC)
                    and data[257:262] != b'ustar' and not is_zipfile(BytesIO(data)),
                    f'Nested archive: {name}')
    if args.inventory:
        args.inventory.write_bytes(encoded({
            'release': release_id, 'entries': len(files), 'bytes': args.output.stat().st_size,
            'zip_sha256': sha256(args.output.read_bytes()).hexdigest(),
            'dependencies': dependencies,
            'files': {name: sha256(data).hexdigest() for name, data in sorted(files.items())},
        }))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('chunker', 'chunker-license', 'tokenizer', 'output', 'inventory'):
        parser.add_argument('--' + flag, type=Path, required=flag != 'inventory')
    parser.add_argument('--wheels', type=Path, nargs='+', required=True)
    parser.add_argument('--python', nargs=3, required=True, type=Path, metavar='INTERPRETER')
    build(parser.parse_args())
