"""Private ZIP transport and bounded one-shot launcher for the migration engine."""
import fcntl
from hashlib import file_digest
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
from zipfile import BadZipFile, ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend_python import entry_command
from document_intake import private_dir, sync_directory
from managed_backend import require
from migration_bundle import bundle_review, install_files, seal_bundle, verify_bundle
from site_migration import baseline_digest
from embedding_ledger import EmbeddingLedger

# Bound metadata parsed in memory independently of the streamed file data.
MEMBERS = 30_000
DIRECTORY_BYTES = 24 * 1024 * 1024
MODES = {'export', 'check', 'install'}


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def archive_bounds(path):
    # Check the single-disk central directory before ZipFile allocates it.
    with path.open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        start = max(0, size - 65_557 - 20)
        stream.seek(start)
        tail = stream.read()
        end = tail.rfind(b'PK\x05\x06')
        require(end >= 0 and len(tail) - end >= 22, 'migration_archive_invalid')
        disk, first, count, total, directory_size, offset, comment = struct.unpack_from('<4H2LH', tail, end+4)
        require(disk == first == 0 and len(tail) == end + 22 + comment, 'migration_archive_directory_limit')
        directory_end = start + end
        if end >= 20 and tail[end-20:end-16] == b'PK\x06\x07':
            _, start_disk, record, disks = struct.unpack_from('<4sLQL', tail, end-20)
            require(start_disk == 0 and disks == 1 and record + 56 == directory_end - 20,
                    'migration_archive_directory_limit')
            stream.seek(record)
            signature, length, _, _, disk, first, count, total, directory_size, offset = struct.unpack(
                '<4sQ2H2L4Q', stream.read(56))
            require(signature == b'PK\x06\x06' and length == 44 and disk == first == 0,
                    'migration_archive_directory_limit')
            directory_end = record
    require(0 < count == total <= MEMBERS and directory_size <= DIRECTORY_BYTES and
            offset + directory_size == directory_end, 'migration_archive_directory_limit')
    return total


def unpack(archive, destination):
    """Unpack into a fresh unpublished directory using canonical paths only."""
    member_count = archive_bounds(archive)
    stage = destination.with_name('.' + destination.name)
    if stage.exists():
        shutil.rmtree(private_dir(stage))
    stage.mkdir(mode=0o700)
    with ZipFile(archive) as zipped:
        entries = zipped.infolist()
        require(len(entries) == member_count, 'migration_archive_member_limit')
        size = sum(entry.file_size for entry in entries)
        require(size <= shutil.disk_usage(stage).free, 'migration_archive_space')
        names = set()
        for entry in entries:
            name = entry.orig_filename
            path = PurePosixPath(name)
            canonical = str(path) + ('/' if entry.is_dir() else '')
            kind = stat.S_IFMT(entry.external_attr >> 16)
            require(name == canonical and name.isascii() and len(name) <= 512 and not path.is_absolute()
                    and not set(path.parts) & {'..', '.'} and '\\' not in name and '\x00' not in name
                    and not entry.flag_bits & 1 and name.rstrip('/') not in names
                    and kind in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG),
                    'migration_archive_member_invalid')
            names.add(name.rstrip('/'))
            require(path.parts and path.parts[0] == 'bundle', 'migration_archive_inventory_invalid')
            target = stage.joinpath(*path.parts)
            parent = stage
            for part in (path.parts if entry.is_dir() else path.parts[:-1]):
                parent /= part
                parent.mkdir(mode=0o700, exist_ok=True)
            if entry.is_dir():
                continue
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as output, zipped.open(entry) as source:
                shutil.copyfileobj(source, output, 1024 * 1024)
                require(output.tell() == entry.file_size, 'migration_archive_member_size')
    stage.rename(destination)
    sync_directory(stage.parent)


def execute(mode, slot, release, *approval, fenced=False):
    data = slot.parent/'data'
    if mode == 'export':
        bundle = slot/'bundle'
        if bundle.exists():
            shutil.rmtree(private_dir(bundle))
        manifest = seal_bundle(data, bundle, slot/'wordpress.jsonl', fenced=fenced)
        members = {**manifest['files'], 'manifest.json': [(bundle/'manifest.json').stat().st_size]}
        require(len(members) <= MEMBERS, 'migration_archive_member_limit')
        size = sum(v[0] for v in members.values() if v)
        # Header, path and ZIP64 overhead for each application-generated member.
        overhead = sum(256 + 2 * len(name) for name in members)
        require(size + overhead <= shutil.disk_usage(slot).free, 'migration_archive_space')
        building = slot/'.transfer.zip'
        with ZipFile(building, 'w', compression=ZIP_STORED) as zipped:
            for name, value in sorted(members.items()):
                zipped.write(bundle/name, 'bundle/'+name+('/' if value is None else ''))
        archive_bounds(building)
        size = building.stat().st_size
        building.replace(slot/'transfer.zip')
        shutil.rmtree(bundle)
        sync_directory(slot)
        return {'bytes': size}
    if mode == 'check':
        received = slot/'received'
        if received.exists():
            shutil.rmtree(private_dir(received))
        try:
            unpack(slot/'incoming.zip', received)
        except BadZipFile:
            raise ValueError('migration_archive_invalid') from None
        source = received/'bundle'
        require((source/'manifest.json').is_file(), 'migration_manifest_required')
        manifest = digest(source/'manifest.json')
        return {'manifest': manifest, **bundle_review(verify_bundle(source, manifest)),
                'destination_ledger': baseline_digest(EmbeddingLedger(data/'provider/live.sqlite'))}
    require(mode == 'install' and len(approval)==3, 'migration_transfer_mode')
    expected, baseline, plan = approval
    with (slot.parent/'.setup.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        install_files(data, slot/'received/bundle', expected, stage_only=True, baseline=baseline, plan=plan, reviewed=True)
    return {'installed': expected}


def main():
    action, mode, raw_slot, raw_release, *approval = sys.argv[1:]
    slot, release = private_dir(raw_slot), private_dir(raw_release)
    require(mode in MODES and release.parent.parent == slot.parent and slot.name == 'migration-transfer'
            and re.fullmatch(r'[a-f0-9]{64}', release.name), 'migration_transfer_mode')
    info = (slot.parent/'.migration-transfer.lock').lstat()
    require(stat.S_ISREG(info.st_mode) and os.path.samestat(info, os.fstat(3)), 'migration_transfer_lock')
    fds=(3,)
    if mode=='export':
        require(not approval, 'migration_transfer_mode')
        data=slot.parent/'data'
        for fd, path in enumerate(('provider/owner.lock','documents/.worker.lock','documents/.state.lock'),4):
            require(os.path.samestat((data/path).stat(),os.fstat(fd)), 'migration_source_fence')
        fds=(3,4,5,6)
    if action == 'launch':
        subprocess.Popen(entry_command('migration_transfer.py', 'run', mode, slot, release, *approval), start_new_session=True, pass_fds=fds, cwd=slot,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print('{"started":true}')
        return
    require(action == 'run', 'migration_transfer_mode')

    def timeout(*_):
        raise TimeoutError('migration_transfer_timeout')

    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(300)
    try:
        result = execute(mode, slot, release, *approval, fenced=mode=='export')
    except Exception as error:
        reason = str(error)
        result = {'error': reason if re.fullmatch(r'[a-z_]+', reason) else 'migration_transfer_failed'}
    finally:
        signal.alarm(0)
    temporary = slot/('.'+mode+'.json')
    temporary.write_text(json.dumps(result), encoding='utf-8')
    temporary.replace(slot/(mode+'.json'))
    sync_directory(slot)


if __name__ == '__main__':
    os.umask(0o077)
    main()
