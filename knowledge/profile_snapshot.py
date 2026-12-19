"""Internal PHP policy snapshot parsing for the future execution owner.

Not an HTTP endpoint, caller identity, or authorization lease. The caller must
read the catalogue and credential identity under its owner lock, obtain this
snapshot from trusted WordPress code and recheck each source at the spending
and disclosure boundaries. No previous guidance is put in model input.
"""
from copy import deepcopy
from dataclasses import dataclass, field

import openai_adapter as adapter
import execution_profile as ep
from usage_ledger import Refused

MAX_SNAPSHOT = 512_000


@dataclass(frozen=True)
class ProfileInputs:
    """Fresh trusted service snapshot; never deserialize from browser input."""
    catalogue: dict = field(repr=False)
    saved_policy: dict = field(repr=False)
    credential_revision: str
    php_core_digest: str
    php_policy_digest: str
    php_instructions_digest: str

    def plan(self, mode):
        return ep.plan_profile(self.catalogue, self.saved_policy, mode=mode,
            credential_revision=self.credential_revision,
            php_core_digest=self.php_core_digest,
            php_policy_digest=self.php_policy_digest,
            php_instructions_digest=self.php_instructions_digest)


def inputs_from_php(body, catalogue, credential_revision):
    try:
        value = adapter.decode(body, MAX_SNAPSHOT)
        adapter.fields(value, ('schema', 'saved_policy', 'php_core_digest',
                               'php_policy_digest', 'php_instructions_digest'))
        adapter.require(type(value['schema']) is int and value['schema'] == 1, 'invalid_snapshot')
        current = ep._saved_policy(value['saved_policy'])
        adapter.require(ep._hex(credential_revision) and
            value['php_core_digest'] == ep.core_digest() and
            value['php_policy_digest'] == current.revision and
            value['php_instructions_digest'] == ep._digest(current.developer_instructions().encode('utf-8')),
            'invalid_snapshot')
        # Freeze/validate the owner-supplied catalogue independently. The
        # assignment is still a draft; ProfileInputs does not activate it.
        import model_catalogue as models
        frozen = adapter.decode(models.encoded(catalogue), models.MAX_BYTES)
        return ProfileInputs(frozen, deepcopy(value['saved_policy']), credential_revision,
            value['php_core_digest'], value['php_policy_digest'], value['php_instructions_digest'])
    except Exception:
        raise Refused('policy_snapshot_unavailable') from None
