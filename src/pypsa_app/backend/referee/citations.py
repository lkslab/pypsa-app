"""Shared citation resolver: the referee's own allowed edge into the agent package.

Retrieval and every post-run checker resolve a bundle's `justified_by`
through this module. A citation names a book, a carrier (or method) slug,
and a rung. Resolving it loads the card via agent_contract.knowledge and checks
that rung against the carrier's boundary ladder for the bundle's model.
Every failure and warning lands on the caller's Verdict, never raised
past this module.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_contract import knowledge
from agent_contract.knowledge import (
    CARRIER_BOOKS,
    CarrierSection,
    KnowledgeError,
    Lever,
    MethodSection,
    NetworkAssert,
    VersionAnchor,
)
from pypsa_app.backend.referee.bundle import Justification, ModelName
from pypsa_app.backend.referee.specs import KEYS
from pypsa_app.backend.referee.verdict import Verdict

__all__ = [
    "CARRIER_BOOKS",
    "METHODS_BOOK",
    "SPECS_BOOK",
    "CarrierSection",
    "Lever",
    "MethodSection",
    "NetworkAssert",
    "check_anchor",
    "knowledge_available",
    "resolve_carrier_section",
    "resolve_method_section",
    "resolve_specs_citation",
]

METHODS_BOOK = "methods"
# Book of a study-frame change, whose card is a specs key id, not a knowledge card.
SPECS_BOOK = "specs"
_SPECS_KEY_IDS = frozenset(spec.id for spec in KEYS)


def knowledge_available(knowledge_root: Path | None) -> bool:
    """A fetched checkout, distinguishable from `None` or a not-yet-fetched
    root without shelling out to git ourselves."""
    return knowledge.is_available(knowledge_root)


def check_anchor(
    addr: str,
    label: str,
    anchor: VersionAnchor | None,
    workflow_sha: str | None,
    verdict: Verdict,
) -> None:
    """WARN when a card's model section is anchored at another commit than ours."""
    if anchor is None or not workflow_sha:
        return
    ref = anchor.ref
    if ref.startswith(workflow_sha) or workflow_sha.startswith(ref):
        return
    verdict.warn(
        "anchor-mismatch",
        f"{addr}: {label} is anchored at {ref[:8]} but the project checkout "
        f"is {workflow_sha[:8]} -- the card may not describe this workflow",
    )


def resolve_specs_citation(
    addr: str,
    jb: Justification,
    settled: Mapping[str, Any] | None,
    verdict: Verdict,
) -> None:
    """Check that a specs citation names a settled specs key."""
    if settled is None:
        verdict.skip(
            "specs-citation-skip",
            f"{addr}: specs citation not checked -- no specs available",
        )
    elif jb.card not in _SPECS_KEY_IDS:
        verdict.fail(
            "specs-key-unknown",
            f"{addr}: '{jb.card}' is not a specs key (keys: {sorted(_SPECS_KEY_IDS)})",
        )
    elif jb.card not in settled:
        verdict.fail(
            "specs-key-unsettled",
            f"{addr}: cites specs key '{jb.card}' which is not settled -- "
            "settle it with the user first",
        )
    else:
        verdict.ok("specs-citation", f"{addr}: cites specs key '{jb.card}'")


def resolve_carrier_section(
    addr: str,
    jb: Justification,
    model: ModelName,
    knowledge_root: Path,
    verdict: Verdict,
    workflow_sha: str | None = None,
) -> CarrierSection | None:
    """Resolve a carrier citation via load_carrier + Carrier.section, plus
    the boundary-ladder half of zygon's citation_check (the kind-rung matrix
    half is already enforced bundle-wide by bundle.py's kind-rung-mismatch
    check).
    """
    if jb.book not in CARRIER_BOOKS:
        verdict.fail(
            "book-not-citable",
            f"{addr}: book {jb.book!r} is not a carrier book (citable: "
            f"{list(CARRIER_BOOKS)}) -- cite a card-named carrier",
        )
        return None
    try:
        carrier = knowledge.load_carrier(knowledge_root, jb.card, jb.book)
        section = carrier.section(model)
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None
    check_anchor(
        addr, f"carrier '{jb.card}'", section.version_anchor, workflow_sha, verdict
    )

    ladder = {entry.rung for entry in section.boundary}
    if not ladder:
        verdict.warn(
            "ladder-missing",
            f"{addr}: carrier '{jb.card}' carries no boundary ladder for "
            f"{model} -- rung {jb.rung} is unverifiable",
        )
    elif jb.rung not in ladder:
        verdict.fail(
            "rung-not-on-ladder",
            f"{addr}: cites {jb.rung} but the carrier's boundary ladder for "
            f"{model} only has {sorted(ladder)}",
        )
    return section


def resolve_method_section(
    addr: str,
    jb: Justification,
    model: ModelName,
    knowledge_root: Path,
    verdict: Verdict,
    workflow_sha: str | None = None,
) -> MethodSection | None:
    """A method_payload's citation, resolved via load_method + Method.section."""
    if jb.book != METHODS_BOOK:
        verdict.fail(
            "book-not-citable",
            f"{addr}: a method_payload change must cite the "
            f"{METHODS_BOOK!r} book, got {jb.book!r}",
        )
        return None
    try:
        section = knowledge.load_method(knowledge_root, jb.card).section(model)
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None
    check_anchor(
        addr, f"method '{jb.card}'", section.version_anchor, workflow_sha, verdict
    )
    return section
