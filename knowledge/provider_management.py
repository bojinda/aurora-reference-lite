"""Managed provider credential files and accounting request validation."""
import os
from hashlib import sha256
from hmac import compare_digest
import re
import secrets

from live_execution import private_dir, check_private, read_provider_secret
from provider_connections import DEFAULT
from provider_service import _write_new
from usage_ledger import Refused, LedgerUnavailable

ZERO = {'daily': 0, 'monthly': 0}


def _file_revision(info):
    # Metadata only, never a digest of the key.
    return sha256(repr((info.st_dev,info.st_ino,info.st_mtime_ns,info.st_ctime_ns)).encode('ascii')).hexdigest()


def credential_revision(directory, connection=DEFAULT):
    directory = private_dir(directory)
    try:
        info = (directory/connection.key_file).lstat()
        check_private(info, writable=False)
    except FileNotFoundError:
        return 'missing'
    except (OSError, LedgerUnavailable):
        return None
    try:
        read_provider_secret(directory, connection)
    except LedgerUnavailable:
        return None
    return _file_revision(info)


def credential_edit_revision(directory, connection=DEFAULT):
    """A privately owned empty file from an interrupted first save is repairable."""
    revision = credential_revision(directory, connection)
    if revision is not None:
        return revision
    try:
        info = (directory/connection.key_file).lstat()
        check_private(info)
        if info.st_size == 0:
            return 'empty-' + _file_revision(info)
    except (OSError, LedgerUnavailable):
        pass
    return None


def credential_stages(directory):
    return [path for path in directory.iterdir() if re.fullmatch(r'\.key-stage-[a-f0-9]{32}', path.name)]


def sync_credentials(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def clean_credential_stages(directory):
    """Caller holds the existing exclusive owner lock."""
    directory = private_dir(directory)
    for stage in credential_stages(directory):
        # Remove only names reserved by the writer. Unlink neither follows a
        # symlink nor changes the canonical credential, even after first link.
        stage.unlink()
    sync_credentials(directory)


def save_credential_file(directory, expected, key, connection=DEFAULT):
    """Exclusive owner calls this under its mutex. No key in DB or response."""
    if type(key) is not str or not connection.key_pattern.fullmatch(key.encode('ascii',errors='replace')):
        raise Refused('invalid_provider_key')
    if type(expected) is not str or not re.fullmatch(r'missing|(?:empty-)?[0-9a-f]{64}', expected):
        raise Refused('credential_changed')
    directory = private_dir(directory)
    clean_credential_stages(directory)
    current = credential_edit_revision(directory, connection)
    if current is None or current != expected:
        raise Refused('credential_changed')
    name = '.key-stage-' + secrets.token_hex(16)
    tmp = directory/name
    target = directory/connection.key_file
    try:
        _write_new(directory, name, key.encode('ascii') + b'\n')
        if credential_edit_revision(directory, connection) != expected:
            raise Refused('credential_changed')
        if current == 'missing':
            # Exclusive publication also protects against the legacy host CLI.
            try:
                os.link(tmp, target, follow_symlinks=False)
            except FileExistsError:
                raise Refused('credential_changed') from None
        else:
            os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
        sync_credentials(directory)
    if not compare_digest(read_provider_secret(directory, connection).value,key):
        raise LedgerUnavailable('credential save unconfirmed')
    return {'status':'saved','credential':'staged_not_verified'}


def exact(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise Refused('invalid_request')
    return value
