"""Reviewed server connections. Catalogue records refer to IDs, never URLs or secrets."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Connection:
    id: str
    label: str
    contract: str
    host: str
    key_file: str
    key_pattern: re.Pattern
    rate_prefix: str
    receipt_prefix: str
    count_path: str | None
    generate_path: str
    exact_count: bool
    verify_path: str | None = None


RESPONSES = 'openai-responses-text-v1'
DEFAULT = Connection('openai-default', 'OpenAI', RESPONSES, 'api.openai.com', 'openai.key',
                     re.compile(rb'sk-(?!ant-)[A-Za-z0-9_-]{16,512}'), 'openai-catalogue-', 'resp_',
                     '/v1/responses/input_tokens', '/v1/responses', True, '/v1/models')
CONNECTIONS = {DEFAULT.id: DEFAULT}


# Only immutable receipt, rate and plan identities from predecessor ledgers.
@dataclass(frozen=True)
class ArchivedProvider:
    id: str
    contract: str
    rate_prefix: str
    receipt_prefix: str
    exact_count: bool = False


MESSAGES = 'anthropic-messages-text-v1'
ANTHROPIC = ArchivedProvider('anthropic-default', MESSAGES, 'anthropic-catalogue-', 'msg_')
OLLAMA = ArchivedProvider('ollama-default', 'ollama-chat-text-v1', 'ollama-catalogue-', 'ollama_')
HISTORICAL = {item.id: item for item in (DEFAULT, ANTHROPIC, OLLAMA)}


INDEPENDENT_ANTHROPIC = 'independent-anthropic'


@dataclass(frozen=True)
class FundingScope:
    project: str | None
    connections: frozenset[str]

    @property
    def legacy(self):
        return self.project


def allocation_scope(project, connections):
    return FundingScope(project, frozenset(connections))


def rate_connection(version):
    return next((c for c in HISTORICAL.values() if version.startswith(c.rate_prefix)), DEFAULT)
