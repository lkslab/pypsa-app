"""Carrier names as a chart letters them: the rules of `carrier_names.json`.

The client applies the same table (`lib/registry/carrier-names.json`).
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["display_name"]

_TABLE: Final = Path(__file__).with_name("carrier_names.json")
_CARRIER_SUFFIX: Final = "-Carrier"


@cache
def _rules() -> tuple[tuple[re.Pattern[str], str, str | None], ...]:
    rules: list[dict[str, Any]] = json.loads(_TABLE.read_text(encoding="utf-8"))[
        "rules"
    ]
    out = []
    for rule in rules:
        phrase = re.escape(rule["from"])
        dimension = rule.get("dimension")
        body = f"^{phrase}$" if dimension else rf"(?<![^\W_]){phrase}(?![^\W_])"
        out.append((re.compile(body, re.IGNORECASE), rule["to"], dimension))
    return tuple(out)


def _literal(to: str) -> Callable[[re.Match[str]], str]:
    """A `re.sub` replacement that inserts `to` verbatim, backslashes included."""
    return lambda _m: to


def display_name(name: str, dimension: str = "carrier") -> str:
    """`name` rewritten by the rules, minus `-Carrier`, first letter upper-cased."""
    shown = name.strip().removesuffix(_CARRIER_SUFFIX)
    for pattern, to, rule_dimension in _rules():
        if rule_dimension is None or rule_dimension == dimension:
            shown = pattern.sub(_literal(to), shown)
    return shown[:1].upper() + shown[1:]
