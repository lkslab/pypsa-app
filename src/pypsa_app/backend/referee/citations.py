"""Shared citation resolver: the referee's own allowed edge into the agent package.

Retrieval and every post-run checker resolve a bundle's `justified_by`
through this module. A citation names a book, a carrier (or method) slug,
and a rung. Resolving it loads the card via agent.knowledge and checks
that rung against the carrier's boundary ladder for the bundle's model.
Every failure and warning lands on the caller's Verdict, never raised
past this module.

`parse_refs`/`unresolved_refs` resolve report.md's other kind of citation, a
`<!-- refs: ... -->` comment naming rows of the policy registry
(agent.registry), checked against `record_ids` rather than the knowledge
base's cards.
"""

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent import knowledge
from agent.knowledge import (
    CARRIER_BOOKS,
    CarrierSection,
    KnowledgeError,
    Lever,
    MethodSection,
    NetworkAssert,
    VersionAnchor,
)
from agent.registry import TABLES, RegistryError, Table, record_ids
from pypsa_app.backend.referee.bundle import Justification, ModelName
from pypsa_app.backend.referee.specs import KEYS
from pypsa_app.backend.referee.verdict import Verdict

__all__ = [
    "CARRIER_BOOKS",
    "METHODS_BOOK",
    "REFS_RE",
    "SPECS_BOOK",
    "TABLE_FILES",
    "CarrierSection",
    "Lever",
    "MethodSection",
    "NetworkAssert",
    "check_anchor",
    "knowledge_available",
    "parse_refs",
    "resolve_carrier_section",
    "resolve_method_section",
    "resolve_specs_citation",
    "unresolved_refs",
]

METHODS_BOOK = "methods"
# The book a study-frame change cites; its card is a specs key id, resolved
# against the settled specs rather than a knowledge card.
SPECS_BOOK = "specs"
_SPECS_KEY_IDS = frozenset(spec.id for spec in KEYS)

REFS_RE = re.compile(r"<!--\s*refs:\s*(.*?)-->", re.S)
# The policy registry's tables, as report.md refs comments name them.
TABLE_FILES: tuple[str, ...] = tuple(f"{table}.csv" for table in TABLES)
_TABLES_BY_CSV: dict[str, Table] = dict(zip(TABLE_FILES, TABLES, strict=True))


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
    """WARN when a card's model section was written against another commit
    than the project's checkout. Skipped when either side is unknown."""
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
    """A specs citation: the card names a specs key, which must be settled."""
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
    elif settled.get(jb.card) is None:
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
    """The carrier lookup, a thin wrapper over load_carrier + Carrier.section, plus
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


def parse_refs(text: str) -> list[tuple[str, str]]:
    """[(table, record_id)] from every `refs:` comment in text.

    Each comment holds ';'-separated entries, each `<table>.csv
    <record_id>` (e.g. "targets.csv abc; regulation.csv def"). An entry
    missing its record id parses with an empty second element. The caller
    decides what to do with a table or id that turns out not to resolve.
    """
    refs: list[tuple[str, str]] = []
    for body in REFS_RE.findall(text):
        for raw_entry in body.split(";"):
            entry = raw_entry.strip()
            if not entry:
                continue
            parts = entry.split(None, 1)
            record_id = parts[1].strip() if len(parts) > 1 else ""
            refs.append((parts[0], record_id))
    return refs


def unresolved_refs(
    refs: list[tuple[str, str]], knowledge_root: Path | None
) -> list[str] | None:
    """The "<table>.csv <id>" entries absent from the policy registry.

    None when the registry itself is unavailable, either no knowledge root
    was given or a named table's csv could not be loaded. A ref naming a
    table outside the registry is skipped here. The caller flags that case
    on its own terms.
    """
    if knowledge_root is None:
        return None
    ids_by_csv: dict[str, frozenset[str]] = {}
    unresolved: list[str] = []
    for table_csv, record_id in refs:
        table = _TABLES_BY_CSV.get(table_csv)
        if table is None:
            continue
        if table_csv not in ids_by_csv:
            try:
                ids_by_csv[table_csv] = record_ids(knowledge_root, table)
            except RegistryError:
                return None
        if record_id not in ids_by_csv[table_csv]:
            unresolved.append(f"{table_csv} {record_id}")
    return unresolved
