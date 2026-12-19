"""Safe file operations used by the managed model catalogue."""
import os

from live_execution import private_dir, check_private
from usage_ledger import LedgerUnavailable


def _read_private(directory, name, limit):
    directory = private_dir(directory)
    fd = None
    try:
        fd = os.open(directory/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
        st = os.fstat(fd)
        check_private(st,writable=False)
        if not 1 <= st.st_size <= limit:raise ValueError
        value = os.read(fd,limit+1)
        if len(value)!=st.st_size:raise ValueError
        return value
    except (OSError,ValueError):
        raise LedgerUnavailable('private file unavailable') from None
    finally:
        if fd is not None:os.close(fd)


def _write_new(directory, name, value):
    # Exclusive creation; never overwrite an existing path or follow a symlink.
    directory=private_dir(directory)
    fd=None
    try:
        fd=os.open(directory/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        os.fchmod(fd,0o600)
        if os.write(fd,value)!=len(value):raise OSError('short write')
        os.fsync(fd)
        check_private(os.fstat(fd))
        dfd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:os.fsync(dfd)
        finally:os.close(dfd)
    except OSError:
        # On partial or ambiguous write preserve the file. No blind retry.
        raise LedgerUnavailable('private file creation not confirmed') from None
    finally:
        if fd is not None:os.close(fd)
