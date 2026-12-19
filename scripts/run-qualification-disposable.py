#!/usr/bin/env python3
"""Lifecycle for the existing WordPress qualification fixture."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import uuid

GIB = 1024 ** 3
TMP = Path('/tmp')
NAME = re.compile(r'arq-[a-z0-9_]{8}')
MARKER = '.aurora-qualification-owner.json'
LOCK = '.run.lock'


def available(path):
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def usage(path):
    device = path.lstat().st_dev
    seen_links = set()

    def allocated(entry):
        try:
            info = entry.lstat()
        except (FileNotFoundError, NotADirectoryError):
            # A fixture can close a Unix socket or rename a temporary file during a sample.
            return 0
        if info.st_dev != device:
            return 0
        if not stat.S_ISDIR(info.st_mode):
            if info.st_nlink > 1:
                if info.st_ino in seen_links:
                    return 0
                seen_links.add(info.st_ino)
            return info.st_blocks * 512
        size = info.st_blocks * 512
        try:
            with os.scandir(entry) as children:
                for child in children:
                    size += allocated(Path(child.path))
        except (FileNotFoundError, NotADirectoryError):
            return size
        return size

    return allocated(path)


def record(file, **fields):
    with file.open('a', encoding='utf-8') as stream:
        print(json.dumps(fields, sort_keys=True), file=stream)


def verified(root):
    if root.parent != TMP or not NAME.fullmatch(root.name) or root.resolve() != root:
        raise ValueError('Use the exact /tmp/arq- directory created by this runner.')
    info = root.lstat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Unexpected disposable directory owner or permissions.')
    marker = root / MARKER
    info = marker.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise ValueError('Invalid disposable directory marker.')
    data = json.loads(marker.read_text())
    if data.get('path') != str(root) or data.get('owner') != os.getuid():
        raise ValueError('Disposable directory marker does not match.')
    uuid.UUID(data['token'])
    return data


def lock(directory, create=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if create else 0)
    fd = os.open(directory / LOCK, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError('Invalid disposable directory lock.')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def remove(root, expected):
    if verified(root) != expected:
        raise ValueError('Disposable directory identity changed.')
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError('This host lacks descriptor-based directory cleanup.')
    if any(os.path.ismount(path) for base, dirs, _ in os.walk(root) for path in (Path(base)/d for d in dirs)):
        raise RuntimeError('Refusing cleanup across a mounted filesystem.')
    shutil.rmtree(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recover', type=Path, help='Remove one abandoned, marked runner directory after taking its lock')
    parser.add_argument('--evidence', type=Path, help='Persistent output directory for text logs')
    parser.add_argument('--host', type=Path, default=Path('/mnt/c'))
    parser.add_argument('--limit-gib', type=float, default=4)
    parser.add_argument('--inputs', type=Path, help='Shared disposable tool inputs included when reporting measured storage')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.recover:
        root = args.recover
        expected = verified(root)
        try:
            fd = lock(root)
        except BlockingIOError:
            print('Qualification case is active. Its directory has been retained.', flush=True)
            return 1
        try:
            remove(root, expected)
            print('Removed verified abandoned directory', root)
        finally:
            os.close(fd)
        return 0

    command = args.command[1:] if args.command and args.command[0] == '--' else args.command
    if not command or not args.evidence or args.limit_gib <= 0:
        parser.error('A command, positive storage budget and persistent evidence directory are required.')
    if not os.path.ismount(args.host):
        parser.error('Windows storage mount is unavailable.')
    cap = int(args.limit_gib * GIB)
    args.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
    report = args.evidence / 'storage.jsonl'
    linux, windows = available(TMP), available(args.host)
    shared = usage(args.inputs) if args.inputs else 0
    record(report, event='preflight', linux_available=linux, windows_available=windows,
           case_budget=cap, shared_input_bytes=shared)
    if linux < cap + 4 * GIB or windows < cap + 12 * GIB:
        raise RuntimeError('Available Linux or Windows storage is below the case budget plus reserve.')

    root = Path(tempfile.mkdtemp(prefix='arq-', dir=TMP))
    evidence_path = args.evidence.resolve()
    if root in evidence_path.parents:
        raise RuntimeError('Evidence must be outside the disposable directory.')
    expected = {'path': str(root), 'owner': os.getuid(), 'token': str(uuid.uuid4())}
    (root / MARKER).write_text(json.dumps(expected))
    fd = lock(root, create=True)
    env = os.environ | {'TMPDIR': str(root), 'AURORA_FIXTURE_ROOT': str(root)}
    record(report, event='created', directory=str(root))
    process = None
    peak = 0
    reason = None
    code = 1
    def interrupted(number, _):
        nonlocal reason
        reason = signal.Signals(number).name
    for sig in [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]:
        signal.signal(sig, interrupted)
    try:
        with (args.evidence / 'qualification.log').open('wb') as log:
            process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True, pass_fds=(fd,))
            while process.poll() is None and reason is None:
                size = usage(root)
                peak = max(peak, size)
                if size > cap or available(TMP) < 4 * GIB or available(args.host) < 12 * GIB:
                    reason = 'storage limit'
                    break
                time.sleep(0.8)
            if reason is None:
                code = process.wait()
    finally:
        if process is not None and process.poll() is None:
            # This group belongs to the Popen above. The PID namespace kills detached workers.
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        peak = max(peak, usage(root))
        # Preserve additional fixture evidence only when explicitly named by the fixture.
        for name in ('fixture-integrity.json',):
            item = root / name
            if item.is_file() and not item.is_symlink() and item.stat().st_size < 1024 * 1024:
                shutil.copyfile(item, args.evidence / name)
        if code != 0:
            for name in ('wordpress-cli.log', 'database.log', 'web.log', 'destination.log'):
                item = root / 'run' / name
                if item.is_file() and not item.is_symlink():
                    with item.open('rb') as source:
                        source.seek(max(0, item.stat().st_size - 64 * 1024))
                        (args.evidence / name).write_bytes(source.read(64 * 1024))
        remove(root, expected)
        os.close(fd)
        record(report, event='cleaned', directory=str(root), exit_code=code, reason=reason,
               case_peak_sampled_bytes=peak, shared_input_bytes=shared, residual_case_bytes=0,
               linux_available=available(TMP), windows_available=available(args.host))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
