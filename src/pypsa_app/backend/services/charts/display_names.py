"""Carriers as a Result plot letters them: the rules of `carrier_names.json`,
the same table the client's `carrier-names.ts` applies to every chart. Ids in
queries and specs stay raw; this is for the words a note or a merge compares.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Final, NamedTuple

__all__ = ["display_name"]

_TABLE: Final = Path(__file__).with_name("carrier_names.json")


class _Rule(NamedTuple):
    pattern: re.Pattern[str]
    name: str
    dimension: str | None


@cache
def _rules() -> tuple[_Rule, ...]:
    rules = json.loads(_TABLE.read_text(encoding="utf-8"))["rules"]
    out = []
    for rule in rules:
        phrase = re.escape(rule["phrase"])
        # whole words: no letter or digit on either side of the phrase
        body = f"^{phrase}$" if rule.get("whole") else rf"(?<![^\W_]){phrase}(?![^\W_])"
        out.append(
            _Rule(re.compile(body, re.IGNORECASE), rule["name"], rule.get("dimension"))
        )
    return tuple(out)


# pypsa's own name for a carrier a component left unnamed (`hydrogen-Carrier`),
# which the client letters without the suffix too (`chart-style.ts`).
_CARRIER_SUFFIX: Final = "-Carrier"


def display_name(name: str, dimension: str | None = None) -> str:
    """`name` without pypsa's `-Carrier` suffix, with every rule for
    `dimension` applied, then sentence-cased."""
    shown = name.strip().removesuffix(_CARRIER_SUFFIX)
    for rule in _rules():
        if rule.dimension is None or rule.dimension == dimension:
            # the name is literal text, not a template with group references
            shown = rule.pattern.sub(rule.name.replace("\\", r"\\"), shown)
    return shown[:1].upper() + shown[1:]
