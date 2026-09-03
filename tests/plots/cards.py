"""The CardCase table test_cards.py renders against.

One case per (card, mode) combination the ported card supports. `suffix`
names the pin file under tests/fixtures/plots/expected/<card><suffix>.json
and disambiguates modes of the same card (plain vs +ref).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class CardCase:
    """One card render the QA harness exercises.

    mode selects the CLI shape test_cards.py builds:
      single        --network/--source, --reference none
      ref           --network/--source, --reference the same network
                    (self-reference: a zero-delta exercise of the
                    reference path with no second solved network needed)
      multi         --networks/--sources (comparative cards)
      compare_runs  --network/--source plus --network-b/--source-b
    """

    card: str
    suffix: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    mode: Literal["single", "ref", "multi", "compare_runs"] = "single"


CARDS: list[CardCase] = [
    CardCase(card="capacity_mix", suffix="", mode="single"),
    CardCase(card="capacity_mix", suffix="+ref", mode="ref"),
]
