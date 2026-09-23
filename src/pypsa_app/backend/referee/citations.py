"""Shared citation resolver: the referee's own allowed edge into the agent package.

Retrieval and every post-run checker resolve a bundle's `justified_by`
through this module. A citation names a book, a carrier card (or method)
id, and a rung. Resolving it loads the card via agent.knowledge and checks
that rung against the card's boundary ladder for the bundle's model.
Every failure and warning lands on the caller's Verdict, never raised
past this module.

`parse_refs`/`unresolved_refs` resolve report.md's other kind of citation, a
`<!-- refs: ... -->` comment naming rows of the policy registry
(agent.registry), checked against `record_ids` rather than the knowledge
base's cards.
"""

import re
from pathlib import Path
from typing import Any

from agent.knowledge import (
    CARRIER_BOOKS,
    KnowledgeError,
    is_checkout,
    load_carrier,
    load_method,
    model_section,
)
from agent.registry import TABLES, RegistryError, Table, record_ids
from pypsa_app.backend.referee.bundle import Justification, ModelName
from pypsa_app.backend.referee.verdict import Verdict

METHODS_BOOK = "methods"
# The book a study-frame change cites; the card is a specs key. Resolved
# by referee.frame, never through a knowledge card.
SPECS_BOOK = "specs"

REFS_RE = re.compile(r"<!--\s*refs:\s*(.*?)-->", re.S)
# The policy registry's tables, as report.md refs comments name them.
TABLE_FILES: tuple[str, ...] = tuple(f"{table}.csv" for table in TABLES)
_TABLES_BY_CSV: dict[str, Table] = dict(zip(TABLE_FILES, TABLES, strict=True))


def knowledge_available(knowledge_root: Path | None) -> bool:
    """A fetched checkout, distinguishable from `None` or a not-yet-fetched
    root without shelling out to git ourselves."""
    return knowledge_root is not None and is_checkout(knowledge_root)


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
    model: ModelName,
    knowledge_root: Path,
    verdict: Verdict,
    workflow_sha: str | None = None,
) -> dict[str, Any] | None:
    """find_carrier, a thin wrapper over load_carrier + model_section, plus the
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
        card = load_carrier(knowledge_root, jb.card, jb.book)
        section = model_section(card, model)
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
    model: ModelName,
    knowledge_root: Path,
    verdict: Verdict,
    workflow_sha: str | None = None,
) -> dict[str, Any] | None:
    """A method citation, resolved via load_method + model_section."""
    if jb.book != METHODS_BOOK:
        verdict.fail(
            "book-not-citable",
            f"{addr}: a method citation must name the {METHODS_BOOK!r} book, "
            f"got {jb.book!r}",
        )
        return None
    try:
        method = load_method(knowledge_root, jb.card)
        section = model_section(method, model)
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None
    check_anchor(addr, f"method '{jb.card}'", section, workflow_sha, verdict)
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
