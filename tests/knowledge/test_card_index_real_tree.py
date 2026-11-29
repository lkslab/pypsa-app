"""The card index against the real knowledge tree: its token budget and coverage.

The index sits in every request's instructions, so a tree that grows past the
budget fails here with the lines to trim. Skipped when the tree is not fetched
(`make deps`), a failure under REQUIRE_KNOWLEDGE_TESTS=1.
"""

import math

import pytest

from knowledge import MODELS, Knowledge, Model
from pypsa_app.backend.agent.knowledge_tools import card_index
from pypsa_app.backend.settings import KNOWLEDGE_ROOT

pytestmark = pytest.mark.knowledge

# The repo has no tokenizer; about four characters per token holds for English
# prose under the common BPE tokenizers.
CHARS_PER_TOKEN = 4
INDEX_TOKEN_BUDGET = 20_000


def _open(model: Model) -> Knowledge:
    handle = Knowledge.open(KNOWLEDGE_ROOT, model)
    assert handle is not None
    return handle


@pytest.mark.parametrize("model", MODELS)
def test_card_index_stays_under_the_token_budget(model: Model):
    text = card_index(_open(model))

    tokens = math.ceil(len(text) / CHARS_PER_TOKEN)
    longest = sorted(text.splitlines(), key=len, reverse=True)[:5]
    detail = "\n".join(f"{len(line):>5}  {line}" for line in longest)
    assert tokens < INDEX_TOKEN_BUDGET, (
        f"the {model} card index is about {tokens} tokens; longest lines:\n{detail}"
    )


def _groups(text: str) -> dict[str, list[str]]:
    """The index's card lines by group header (`Topics`, `Carriers`, `Methods`)."""
    groups: dict[str, list[str]] = {}
    for block in text.split("\n\n"):
        header, *lines = block.splitlines()
        if header.endswith(":") and lines and all(ln.startswith("- ") for ln in lines):
            groups[header[:-1]] = lines
    return groups


@pytest.mark.parametrize("model", MODELS)
def test_card_index_lists_every_card_once(model: Model):
    """The budget cannot pass by dropping cards."""
    handle = _open(model)
    groups = _groups(card_index(handle))

    expected = {
        "Topics": [f"- {t.id}: " for t in handle.topics()],
        "Carriers": [f"- {c.id} [{c.book}]: " for c in handle.carriers()],
        "Methods": [f"- {m.id}: " for m in handle.methods()],
    }
    for group, prefixes in expected.items():
        lines = groups.get(group, [])
        assert len(lines) == len(prefixes), group
        for prefix in prefixes:
            assert sum(line.startswith(prefix) for line in lines) == 1, prefix
