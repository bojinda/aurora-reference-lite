"""Local operator accounting recovery for the installed provider ledger."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def _recover(args):
    from embedding_execution import EmbeddingOwner
    from quota_admin import Administrator
    from usage_ledger import MessageUsage, Refused, Units

    parser = argparse.ArgumentParser(prog='backend_python.py entry usage-recovery')
    parser.add_argument('state_directory', type=Path)
    parser.add_argument('--actor', required=True, type=int, help='Numeric WordPress administrator account')
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('list')
    resolve = commands.add_parser('resolve')
    resolve.add_argument('operation')
    resolve.add_argument('stage', type=int, help='Stage ordinal, or -1 for a direct answer')
    resolve.add_argument('decision', choices=('estimated','confirmed','no-charge'))
    resolve.add_argument('--reference', required=True, help='Local evidence reference or reason for estimating')
    resolve.add_argument('--receipt')
    resolve.add_argument('--input-tokens', type=int)
    resolve.add_argument('--output-tokens', type=int)
    resolve.add_argument('--cache-read', type=int)
    resolve.add_argument('--cache-write-5m', type=int)
    resolve.add_argument('--cache-write-1h', type=int)
    options = parser.parse_args(args)
    admin = Administrator(options.actor, True)  # The privileged host operator supplies the audit actor.
    admin.require()
    with EmbeddingOwner(options.state_directory, managed=True) as owner:
        if options.action == 'list':
            result = owner.reconciliation_status(admin)
        else:
            actual = None
            counts = options.input_tokens, options.output_tokens
            cache = options.cache_read, options.cache_write_5m, options.cache_write_1h
            if any(count is not None for count in counts + cache):
                if any(count is None for count in counts):
                    raise Refused('both_provider_token_counts_required')
                if any(n is not None for n in cache):
                    if None in cache:
                        raise Refused('all_cache_counts_required')
                    actual = MessageUsage(*counts, cache_read=cache[0], cache_write_5m=cache[1],
                                          cache_write_1h=cache[2], stop_reason='reconciled')
                else:
                    actual = Units(*counts)
            result = owner.reconcile_usage(admin, options.operation, options.stage, options.decision,
                                            options.reference, receipt=options.receipt, actual=actual)
    print(json.dumps(result, sort_keys=True))


def usage_recovery(args):
    """Dispatch from the checked backend entry using the existing provider owner."""
    from usage_ledger import LedgerUnavailable, Refused

    try:
        _recover(args)
    except Refused as exc:
        sys.exit('Recovery refused: ' + exc.reason)
    except (LedgerUnavailable, OSError, ValueError, KeyboardInterrupt):
        sys.exit('Recovery unavailable. Check the private provider directory and wait for its worker to finish.')


if __name__ == '__main__':
    sys.exit('Use the matched release interpreter with -I -S -B and backend_python.py entry usage-recovery.')
