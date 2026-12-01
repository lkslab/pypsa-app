"""Citation checks: does each change's `justified_by` resolve?

A citation names a book, a card and a rung. A `specs` book cites a settled specs
key, a carrier book resolves through the caller's `CardResolver` and the rung is
checked against the carrier's boundary ladder. Every failure lands on the
returned Verdict, never raised past this module.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from knowledge import (
    CARRIER_BOOKS,
    Carrier,
    CarrierBook,
    CarrierSection,
    KnowledgeError,
    Lever,
    anchor_matches,
)
from pypsa_app.backend.schemas.study import ConfigChange, Verdict
from pypsa_app.backend.services.study.specs import KEYS

# Book of a study-frame change, whose card is a specs key id, not a knowledge card.
SPECS_BOOK = "specs"
_SPECS_KEY_IDS = frozenset(spec.id for spec in KEYS)


class CardResolver(Protocol):
    """The loaded knowledge for one model: carrier cards and the model's pin."""

    @property
    def model(self) -> str | None:
        """The model id the cards are composed for."""
        ...

    @property
    def pin(self) -> str | None:
        """The ref the model's cards describe, the manifest's pinned ref."""
        ...

    def carrier(
        self, slug: str, book: CarrierBook | None = None
    ) -> tuple[Carrier, CarrierSection]:
        """The carrier card and the model's section, raising `KnowledgeError`."""
        ...


def lever_covers(levers: list[Lever], key: str) -> str | None:
    """Which of a carrier section's levers covers `key`, or None.

    A cover is an exact match or a prefix relation in either direction (a
    lever may record a parent path).
    """
    for lever in levers:
        lk = lever.key
        if key == lk or key.startswith(lk + ".") or lk.startswith(key + "."):
            return lk
    return None


def _check_specs_citation(
    addr: str, card: str, settled: Mapping[str, Any], verdict: Verdict
) -> None:
    if card not in _SPECS_KEY_IDS:
        verdict.fail(
            "specs-key-unknown",
            f"{addr}: '{card}' is not a specs key (keys: {sorted(_SPECS_KEY_IDS)})",
        )
    elif card not in settled:
        verdict.fail(
            "specs-key-unsettled",
            f"{addr}: cites specs key '{card}' which is not settled -- "
            "settle it with the user first",
        )
    else:
        verdict.ok("specs-citation", f"{addr}: cites specs key '{card}'")


def _check_carrier_citation(
    addr: str,
    change: ConfigChange,
    cards: CardResolver,
    workflow_sha: str | None,
    verdict: Verdict,
) -> None:
    jb = change.justified_by
    try:
        _, section = cards.carrier(jb.card, jb.book)  # type: ignore[arg-type]
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return

    sha = workflow_sha
    ref = cards.pin
    if sha and ref and not anchor_matches(ref, sha):
        verdict.warn(
            "anchor-mismatch",
            f"{addr}: carrier '{jb.card}' is anchored at {ref[:8]} but the "
            f"project checkout is {sha[:8]} -- the card may not describe this workflow",
        )

    ladder = {entry.rung for entry in section.boundary}
    if not ladder:
        verdict.warn(
            "ladder-missing",
            f"{addr}: carrier '{jb.card}' carries no boundary ladder for "
            f"{cards.model} -- rung {jb.rung} is unverifiable",
        )
    elif jb.rung not in ladder:
        verdict.fail(
            "rung-not-on-ladder",
            f"{addr}: cites {jb.rung} but the carrier's boundary ladder for "
            f"{cards.model} only has {sorted(ladder)}",
        )

    lever = lever_covers(section.levers, change.key)
    if lever:
        verdict.ok(
            "lever-match", f"{addr}: '{change.key}' covered by card lever '{lever}'"
        )
    else:
        verdict.warn(
            "not-in-levers",
            f"{addr}: '{change.key}' not among the cited card's levers -- either "
            "the card is incomplete or the citation is loose",
        )


def check_citations(
    changes: Sequence[ConfigChange],
    *,
    settled: Mapping[str, Any],
    cards: CardResolver | None,
    workflow_sha: str | None,
) -> Verdict:
    """Resolve every change's citation. `cards=None` skips each one."""
    verdict = Verdict(checker="citations")
    for index, change in enumerate(changes):
        addr = f"changes/{index}"
        jb = change.justified_by
        if cards is None:
            verdict.skip(
                "citation-skip",
                f"{addr}: citation not checked -- no knowledge base covers "
                "this workflow",
            )
        elif jb.book == SPECS_BOOK:
            _check_specs_citation(addr, jb.card, settled, verdict)
        elif jb.book in CARRIER_BOOKS:
            _check_carrier_citation(addr, change, cards, workflow_sha, verdict)
        else:
            verdict.fail(
                "book-not-citable",
                f"{addr}: book {jb.book!r} is not citable (citable: "
                f"{[SPECS_BOOK, *CARRIER_BOOKS]}) -- cite a carrier card or a "
                "specs key",
            )
    return verdict
