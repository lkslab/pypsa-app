"""Shared citation resolver: the referee's own allowed edge into the agent package.

Retrieval and every post-run checker resolve a bundle's `justified_by`
through this module. A citation names a book, a carrier card (or method)
id, and a rung. Resolving it loads the card via agent_contract.knowledge and
checks that rung against the card's boundary ladder for the bundle's model.
Every failure and warning lands on the caller's Verdict, never raised
past this module.
"""

from pathlib import Path
from typing import Any

from agent_contract import knowledge
from agent_contract.knowledge import (
    CARRIER_BOOKS,
    KnowledgeError,
    Model,
)
from pypsa_app.backend.referee.bundle import Justification
from pypsa_app.backend.referee.verdict import Verdict

METHODS_BOOK = "methods"
# The book a study-frame change cites; the card is a specs key. Resolved
# by referee.frame, never through a knowledge card.
SPECS_BOOK = "specs"


def knowledge_available(knowledge_root: Path | None) -> bool:
    """A fetched checkout, distinguishable from `None` or a not-yet-fetched
    root without shelling out to git ourselves."""
    return knowledge.is_available(knowledge_root)


def check_anchor(
    addr: str,
    label: str,
    section: dict[str, Any],
    workflow_sha: str | None,
    verdict: Verdict,
) -> None:
    """WARN when a card's model section was written against another commit
    than the project's checkout. Skipped when either side is unknown."""
    anchor = section.get("version_anchor") or {}
    ref = str(anchor.get("ref") or "") if isinstance(anchor, dict) else ""
    if not ref or not workflow_sha:
        return
    if (
        ref == workflow_sha
        or ref.startswith(workflow_sha)
        or workflow_sha.startswith(ref)
    ):
        return
    verdict.warn(
        "anchor-mismatch",
        f"{addr}: {label} is anchored at {ref[:8]} but the project checkout "
        f"is {workflow_sha[:8]} -- the card may not describe this workflow",
    )


def resolve_carrier_section(
    addr: str,
    jb: Justification,
    model: Model,
    knowledge_root: Path,
    verdict: Verdict,
    workflow_sha: str | None = None,
) -> dict[str, Any] | None:
    """find_carrier, a thin wrapper over load_carrier + Carrier.section, plus the
    boundary-ladder half of zygon's citation_check (the kind-rung matrix half
    is already enforced bundle-wide by bundle.py's kind-rung-mismatch check).
    """
    if jb.book not in CARRIER_BOOKS:
        verdict.fail(
            "book-not-citable",
            f"{addr}: book {jb.book!r} is not a carrier book (citable: "
            f"{list(CARRIER_BOOKS)}, plus {METHODS_BOOK!r} for a method card "
            f"and {SPECS_BOOK!r} for a study-frame key) -- cite a carrier "
            "card by its book and id",
        )
        return None
    try:
        card = knowledge.load_carrier(knowledge_root, jb.card, jb.book)
        section = card.section(model).model_dump(mode="json")
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None
    check_anchor(addr, f"carrier card '{jb.card}'", section, workflow_sha, verdict)

    ladder = {entry.get("rung") for entry in section.get("boundary") or []}
    if not ladder:
        verdict.warn(
            "ladder-missing",
            f"{addr}: carrier card '{jb.card}' carries no boundary ladder for "
            f"{model} -- rung {jb.rung} is unverifiable",
        )
    elif jb.rung not in ladder:
        verdict.fail(
            "rung-not-on-ladder",
            f"{addr}: cites {jb.rung} but the carrier card's boundary ladder for "
            f"{model} only has {sorted(r for r in ladder if r)}",
        )
    return section


def resolve_method_section(
    addr: str,
    jb: Justification,
    model: Model,
    knowledge_root: Path,
    verdict: Verdict,
    workflow_sha: str | None = None,
) -> dict[str, Any] | None:
    """A method citation, resolved via load_method + Method.section."""
    if jb.book != METHODS_BOOK:
        verdict.fail(
            "book-not-citable",
            f"{addr}: a method citation must name the {METHODS_BOOK!r} book, "
            f"got {jb.book!r}",
        )
        return None
    try:
        method = knowledge.load_method(knowledge_root, jb.card)
        section = method.section(model).model_dump(mode="json")
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None
    check_anchor(addr, f"method '{jb.card}'", section, workflow_sha, verdict)
    return section
