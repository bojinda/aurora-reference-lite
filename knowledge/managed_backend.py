"""Private, provider-free setup and readiness for the matched WordPress ZIP."""
from contextlib import ExitStack, contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backend_python import activate_runtime, create_venv, digest, entry_command, host_info, install_dependencies, run


def require(condition, code):
    if not condition:
        raise ValueError(code)


def manifest(package, release_id):
    info = json.loads((package / 'release.json').read_bytes())
    require(info['release'] == release_id, 'release_mismatch')
    return info


def private(path):
    require(path.resolve() == path and path.is_dir() and path.stat().st_uid == os.geteuid()
            and stat.S_IMODE(path.stat().st_mode) == 0o700, 'private_storage_unavailable')
    return path


def verify_package(release, info):
    require(all(digest(release / name) == expected for name, expected in info['files'].items()),
            'package_integrity')


def inspect_runtime(release, data, release_id, *, quiescent=False, publications=None, initialize_zone=None, prior_query_policy=False,
                    allow_deletion=False):
    info = manifest(release, release_id)
    verify_package(release, info)
    installed = activate_runtime(release, info)
    if initialize_zone is not None and not data.exists() and not data.is_symlink():
        # The setup process holds the exclusive installer lock.
        initialize_data(data.parent, release, initialize_zone)
    if publications is not None:
        verify_publications(release, data, legacy=publications, allow_deletion=allow_deletion)
    sys.path.insert(0, str(release / 'knowledge'))
    from contextlib import closing
    from document_intake import CHUNKER_SHA256
    from embedding_ledger import EmbeddingLedger
    from live_execution import LOCK_NAME, STATE_NAME, check_private
    from openai_embeddings import load_tokenizer
    from usage_ledger import LedgerUnavailable
    try:
        import pypdf
        import typing_extensions
        load_tokenizer(release / 'cl100k_base.tiktoken')
    except (ImportError, OSError):
        raise ValueError('dependencies_unavailable') from None

    require(digest(release / 'contract_chunker.py') == CHUNKER_SHA256, 'chunker_mismatch')
    for path in (data, data / 'documents', data / 'provider', data / 'indexes', data / 'tmp'):
        private(path)
    ledger = data / 'provider' / STATE_NAME
    lock = data / 'provider' / LOCK_NAME
    require(ledger.is_file() and lock.is_file(), 'accounting_missing')
    check_private(ledger.lstat())
    check_private(lock.lstat())
    owner = EmbeddingLedger(ledger)
    with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        require(db.execute('PRAGMA user_version').fetchone()[0] == owner.SCHEMA_VERSION, 'accounting_schema')
        try:
            owner._verify_binding_inventory(db)
        except LedgerUnavailable:
            raise ValueError('accounting_unavailable') from None
        if prior_query_policy:
            # This verifier may run with the predecessor's ledger reader.
            # Inspect the persisted marker before asking that reader to open policy.
            policy = db.execute('SELECT policy FROM quota_policy WHERE singleton=1').fetchone()
            require(policy is not None, 'accounting_unavailable')
            require('daily_query_limit' not in json.loads(policy[0]), 'query_policy_forward_recovery')
        row = db.execute('SELECT * FROM control WHERE singleton=1').fetchone()
        month = datetime.now(ZoneInfo(row['timezone'])).strftime('%Y-%m')
        budget = owner._budget(db, month)
        if quiescent:
            require(row['paused'], 'accounting_not_paused')
            require(not budget['active_requests'] or not owner._held(db), 'accounting_reconciliation_required')
            require(not row['fault'], 'accounting_fault')
            require(not budget['active_requests'], 'accounting_outstanding')
    return {'release': release_id, 'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
            'platform': platform.machine(), 'dependencies': installed, 'ledger_schema': owner.SCHEMA_VERSION}


def initialize_data(root, release, zone):
    sys.path.insert(0, str(release / 'knowledge'))
    from document_jobs import Queue
    from embedding_ledger import EmbeddingLedger
    from live_execution import LOCK_NAME, STATE_NAME

    # Build the entire first data directory off to the side. Established data
    # is always inspected in place, including when a ledger is missing.
    with tempfile.TemporaryDirectory(prefix='.initial-', dir=root) as temp:
        data = Path(temp) / 'data'
        data.mkdir()
        for name in ('documents', 'provider', 'indexes', 'tmp'):
            (data / name).mkdir()
        queue = Queue(data / 'documents', release / 'contract_chunker.py', request_only=True)
        queue.close()
        (data / 'provider' / LOCK_NAME).touch(mode=0o600, exist_ok=False)
        ZoneInfo(zone)
        EmbeddingLedger.create_initial(data / 'provider' / STATE_NAME, zone)
        data.rename(root / 'data')


@contextmanager
def idle_data(data):
    """Verify exclusive use of the existing accounting and extraction locks."""
    from stat import S_ISREG
    with ExitStack() as stack:
        for path, error in ((data / 'provider/owner.lock', 'accounting_busy'),
                            (data / 'documents/.worker.lock', 'document_worker_busy')):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            except FileNotFoundError:
                if error == 'document_worker_busy':
                    continue  # No worker has opened this workspace yet.
                raise ValueError('accounting_missing') from None
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            require(S_ISREG(info.st_mode) and info.st_uid == os.geteuid(), 'private_storage_unavailable')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError(error) from None
        yield


def installed_workspace(package, root, release_id, device, inode, *, remove, reset=False):
    """Validate the installer-owned private tree and optionally remove it."""
    manifest(package, release_id)
    host = host_info()
    require('error' not in host, host.get('error'))
    require(shutil.rmtree.avoids_symlink_attacks, 'workspace_removal_unavailable')
    private(root)
    # Storage contract: the private workspace is an ordinary directory tree.
    # st_dev checks detect other filesystems, but cannot detect same-device binds.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent_fd = os.open(root.parent, flags)
        stack.callback(os.close, parent_fd)
        root_fd = os.open(root.name, flags, dir_fd=parent_fd)
        stack.callback(os.close, root_fd)
        info = os.fstat(root_fd)
        parent = os.fstat(parent_fd)
        require((info.st_dev, info.st_ino) == (device, inode), 'workspace_changed')
        require(info.st_uid == parent.st_uid == os.geteuid() and
                stat.S_IMODE(info.st_mode) == 0o700 and info.st_dev == parent.st_dev,
                'unexpected_workspace_ownership')

        def checked_entry(name, directory_fd):
            entry = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            require(entry.st_dev == device and entry.st_uid == info.st_uid,
                    'unexpected_workspace_ownership')
            return entry

        def walk_error(error):
            raise error

        for _, directories, files, directory_fd in os.fwalk('.', dir_fd=root_fd, onerror=walk_error):
            for name in directories + files:
                checked_entry(name, directory_fd)

        if remove:
            try:
                for name in os.listdir(root_fd):
                    if name == '.setup.lock' or (reset and name in ('releases', 'migration-transfer', '.migration-transfer.lock')):
                        continue
                    entry = checked_entry(name, root_fd)
                    if stat.S_ISDIR(entry.st_mode):
                        shutil.rmtree(name, dir_fd=root_fd)
                    else:
                        os.unlink(name, dir_fd=root_fd)
                visible = checked_entry(root.name, parent_fd)
                require(visible.st_ino == inode and stat.S_ISDIR(visible.st_mode), 'workspace_changed')
                if reset:
                    return {'release': release_id, 'workspace': 'reset'}
                # Keep the lock name available until cleanup of other entries finishes.
                os.unlink('.setup.lock', dir_fd=root_fd)
                os.rmdir(root.name, dir_fd=parent_fd)
            except OSError:
                raise ValueError('workspace_removal_failed') from None
    return {'release': release_id, 'workspace': 'removed' if remove else 'verified'}


def setup(package, root, release_id, fresh, zone, seconds=28):
    deadline = time.monotonic() + seconds
    host = host_info()
    require('error' not in host, host.get('error'))
    info = manifest(package, release_id)
    root.mkdir(exist_ok=True)
    private(root)
    with (root / '.setup.lock').open('ab') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        releases = root / 'releases'
        releases.mkdir(exist_ok=True)
        private(releases)
        release = releases / release_id
        data = root / 'data'
        ready = release / 'ready.json'
        if not fresh:
            require(data.is_dir(), 'established_installation_missing')
        retain = not fresh or data.exists() or data.is_symlink() or ready.exists()
        if retain:
            private(data)
            provider = private(data / 'provider')
            require(all((provider / name).is_file() and not (provider / name).is_symlink()
                        for name in ('live.sqlite', 'owner.lock')), 'accounting_missing')
        if ready.is_file():
            return check_from_release(release, data, release_id, deadline, retained=retain)
        if release.exists():
            # An earlier setup can have failed while preparing the private venv.
            shutil.rmtree(private(release))
        release.mkdir()
        for name, expected in info['files'].items():
            relative = Path(name)
            require(not relative.is_absolute() and '..' not in relative.parts, 'package_integrity')
            source = package / relative
            require(not source.is_symlink() and source.is_file() and digest(source) == expected, 'package_integrity')
            target = release / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        shutil.copyfile(package / 'release.json', release / 'release.json')
        python = create_venv(release / 'venv', deadline)
        install_dependencies(python, release, info, deadline)
        # A replacement release only checks the existing data.
        command = [python, '-I', '-S', '-B', release / 'knowledge/managed_backend.py',
                   'check-retained' if retain else 'initialize', release, data, release_id]
        if not retain:
            command.append(zone)
        result = json.loads(run(command, 6, deadline, 'readiness_failed'))
        require(result.get('release') == release_id, result.get('error', 'readiness_failed'))
        write_ready(release, result)
        return result


def write_ready(release, result):
    temp = release / '.ready.json'
    temp.write_text(json.dumps(result), encoding='utf-8')
    temp.replace(release / 'ready.json')


def check_from_release(release, data, release_id, deadline, *, retained):
    private(release)
    tool = release / 'knowledge/managed_backend.py'
    return json.loads(run([release / 'venv/bin/python', '-I', '-S', '-B', tool, 'check-retained' if retained else 'check',
                           release, data, release_id], 7, deadline, 'readiness_failed'))


def start_worker(release, data, release_id, *, owner_fd=3):
    sys.path.insert(0, str(release / 'knowledge'))
    from document_jobs import Queue
    from embedding_index_jobs import pending

    manifest(release, release_id)
    workspace = private(data / 'documents')
    chunker = release / 'contract_chunker.py'
    queue = Queue(workspace, chunker, request_only=True)
    try:
        queued = pending(queue) or queue.work_pending()
    finally:
        queue.close()
    if queued:
        subprocess.Popen(entry_command('document_cli.py', '--work-one-locked', workspace, chunker), cwd=workspace, start_new_session=True,
                         pass_fds=(owner_fd,),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'TMPDIR': str(data / 'tmp')})
    return {'started': queued}


def verify_publications(release, data, *, legacy=False, allow_deletion=False):
    from document_jobs import Queue

    queue = Queue(data / 'documents', release / 'contract_chunker.py', request_only=True)
    try:
        _, pending = queue._publication_state(verify_files=True, legacy=legacy, allow_deletion=allow_deletion)
        require(pending is None, 'publication_pending')
    except (OSError, TypeError, KeyError, ValueError) as error:
        if str(error) in ('publication_pending', 'publication_schema_unsupported'):
            raise
        raise ValueError('publication_integrity') from error
    finally:
        queue.close()


def main():
    os.umask(0o077)
    mode, first, second, release_id, *extra = sys.argv[1:]
    require(len(release_id) == 64 and all(c in '0123456789abcdef' for c in release_id), 'release_mismatch')
    first, second = Path(first), Path(second)
    require(first.is_absolute() and second.is_absolute(), 'private_storage_unavailable')
    if mode in ('check-removal', 'remove-workspace', 'reset-workspace'):
        device, inode = map(int, extra)
        return installed_workspace(first, second, release_id, device, inode, remove=mode != 'check-removal', reset=mode == 'reset-workspace')
    if mode == 'setup':
        require(extra[0] in ('fresh', 'retain'), 'invalid_operation')
        return setup(first, second, release_id, extra[0] == 'fresh', extra[1],
                     int(extra[2]) if len(extra) == 3 else 28)
    if mode == 'initialize':
        return inspect_runtime(first, second, release_id, initialize_zone=extra[0])
    if mode == 'check-retained':
        with idle_data(second):
            return inspect_runtime(first, second, release_id, quiescent=True, publications=False, allow_deletion=True)
    if mode in ('check-quiescent', 'check-cloud-only-update', 'check-legacy-recovery'):
        publications = None if mode == 'check-quiescent' else mode == 'check-legacy-recovery'
        allow_deletion = mode == 'check-cloud-only-update' and extra == ['allow-published-deletion']
        result = inspect_runtime(first, second, release_id, quiescent=True, publications=publications,
                                 allow_deletion=allow_deletion,
                                 prior_query_policy=extra==['prior-query-policy'])
        if mode == 'check-quiescent' and extra == ['cleanup-abandoned']:
            from hosted_research import cleanup_abandoned
            cleanup_abandoned(second, 3)
        if mode == 'check-cloud-only-update':
            from document_jobs import Queue
            queue = Queue(second / 'documents', first / 'contract_chunker.py', request_only=True)
            try:
                publication = queue.published_scopes(archive=True, allow_deletion=allow_deletion)
                require(not publication.get('retired_applicability'), 'retired_applicability')
                result['library_collections'] = publication['library_collections']
            finally:
                queue.close()
            import model_catalogue
            catalogue = second / 'provider' / model_catalogue.NAME
            if catalogue.exists() or catalogue.is_symlink():
                model_catalogue.load(catalogue.parent)
        return result
    if mode == 'check':
        return inspect_runtime(first, second, release_id)
    if mode in ('emergency-pause', 'pause-for-update'):
        # The installed ZIP supplies the control. The retained venv supplies
        # Python and its dependencies even if the selected runtime is down.
        package = Path(__file__).resolve().parents[1]
        info = manifest(package, release_id)
        require(all(digest(package / name) == expected for name, expected in info['files'].items()
                    if name.startswith('knowledge/')), 'package_integrity')
        private(first)
        predecessor_id, actor, *migration_manifest = extra
        require(first.name == predecessor_id,
                'environment_mismatch')
        runtime = manifest(first, predecessor_id)
        activate_runtime(first, runtime)
        require(json.loads((first / 'ready.json').read_bytes())['release'] == predecessor_id,
                'release_mismatch')
        private(second)
        private(second / 'provider')

        from managed_provider import control
        from usage_ledger import LedgerUnavailable
        try:
            return control(second, {'action': 'pause', 'actor': int(actor),
                                   'migration_manifest': migration_manifest[0] if migration_manifest else ''},
                           update_pause=mode == 'pause-for-update')
        except LedgerUnavailable as error:
            code = getattr(error.__cause__, 'sqlite_errorcode', 0)
            raise ValueError('accounting_busy' if (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                             else 'accounting_unavailable') from None
    if mode == 'provider-control':
        activate_runtime(first, manifest(first, release_id))
        from managed_provider import control

        private(second)
        private(second / 'provider')
        raw = sys.stdin.buffer.read(512001)
        require(len(raw) <= 512000, 'invalid_request')
        request = json.loads(raw)
        if request.get('action') == 'enable':
            inspect_runtime(first, second, release_id)
        return control(second, request)
    if mode in ('launch-research', 'supervise-research', 'run-research'):
        activate_runtime(first, manifest(first, release_id))
        from hosted_research import dispatch
        private(second)
        return dispatch(mode, first, second, release_id, extra)
    if mode == 'start-worker':
        activate_runtime(first, manifest(first, release_id))
        return start_worker(first, second, release_id)
    if mode == 'work-pending':
        activate_runtime(first, manifest(first, release_id))
        sys.path.insert(0, str(first / 'knowledge'))
        from document_jobs import Queue

        queue = Queue(private(second / 'documents'), first / 'contract_chunker.py', request_only=True)
        try:
            from embedding_index_jobs import pending
            return {'pending': pending(queue) or queue.work_pending()}
        finally:
            queue.close()
    raise ValueError('invalid_operation')


if __name__ == '__main__':
    try:
        print(json.dumps(main()))
    except ValueError as error:
        code = str(error)
        print(json.dumps({'error': code if code.isascii() and code.replace('_', '').isalnum()
                          and len(code) < 70 else 'readiness_failed'}))
    except BlockingIOError:
        print('{"error":"setup_busy"}')
    except Exception:
        print('{"error":"readiness_failed"}')
