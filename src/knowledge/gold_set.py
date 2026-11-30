"""Gold case validation and the JSON export the retrieval bench reads.

`python -m knowledge.gold_set --model <m> [--root PATH]` prints the export, or
the case errors on stderr with exit 1.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

from pydantic import BaseModel, ConfigDict

from knowledge.cards import (
    CARRIER_BOOKS,
    CARRIER_SECTIONS,
    METHOD_SECTIONS,
    TOPIC_SECTIONS,
    Knowledge,
    Model,
    default_root,
)
from knowledge.errors import KnowledgeError
from knowledge.gold import REGISTRY_KINDS, GoldCase, GoldFact, read_cases
from knowledge.policy import Policy, registry_root

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_ISO2_LENGTH = 2
_SECTIONS = {
    "topics": TOPIC_SECTIONS,
    "carriers": CARRIER_SECTIONS,
    "methods": METHOD_SECTIONS,
}


class CardAnchor(BaseModel):
    """The version anchor of one card's section, or None when it carries none."""

    model_config = ConfigDict(frozen=True)

    anchor: str | None


class GoldExport(BaseModel):
    """The gold cases of one model with the anchors of every card it covers."""

    model_config = ConfigDict(frozen=True)

    model: Model
    digest: str
    cases: list[GoldCase]
    cards: dict[str, CardAnchor]
    # Lowercased technology alias to canonical token, so the bench matches a
    # registry query the way `query_policy` resolves it. Empty without a policy.
    technologies: dict[str, str] = {}


def _carrier(handle: Knowledge, ref: str) -> Any:
    parts = ref.split("/")[1:]
    if len(parts) == 2 and parts[0] in CARRIER_BOOKS:  # noqa: PLR2004
        return handle.carrier(parts[1], parts[0])[1]
    return handle.carrier("/".join(parts))[1]


def _section(handle: Knowledge, ref: str) -> Any:
    """The card's section object for the model, raising `KnowledgeError`."""
    kind, _, slug = ref.partition("/")
    getters: dict[str, Callable[[], Any]] = {
        "topics": lambda: handle.topic(slug)[1],
        "carriers": lambda: _carrier(handle, ref),
        "methods": lambda: handle.method(slug)[1],
        "data_quality": lambda: handle.data_quality(slug),
    }
    if kind in getters:
        return getters[kind]()
    if kind == "inputs":
        if ref not in handle.anchors():
            msg = f"No inputs card '{slug}' for {handle.model}"
            raise KnowledgeError(msg)
        return next(c for c in handle.input_cards() if c.id == slug).section(
            handle.model
        )
    msg = f"'{ref}' is not a card ref (topics/, carriers/, methods/, inputs/, ...)"
    raise KnowledgeError(msg)


def _section_error(kind: str, section: Any, name: str) -> str | None:
    if kind == "data_quality":
        if name not in {*section.families, *section.datasets}:
            return f"section '{name}' is not a family or dataset"
    elif kind not in _SECTIONS:
        return f"section '{name}': {kind} cards take a key"
    elif name not in _SECTIONS[kind]:
        return f"section '{name}' is not one of {list(_SECTIONS[kind])}"
    return None


def _key_error(kind: str, section: Any, key: str) -> str | None:
    if kind == "carriers":
        if key not in {lever.key for lever in section.levers}:
            return f"key '{key}' is not a lever of the card"
    elif kind == "inputs":
        if key not in {f.path for f in section.files}:
            return f"key '{key}' is not a file of the card"
    else:
        return f"key '{key}': {kind} cards take no key"
    return None


def _anchor_error(kind: str, section: Any, anchor: str) -> str | None:
    if kind == "data_quality":
        return "a data_quality fact carries no anchor"
    if section.version_anchor is None:
        return f"anchor '{anchor}' given, but the card's section has no version_anchor"
    current = section.version_anchor.ref
    if anchor != current:
        return f"anchor '{anchor}' is stale, the card is at '{current}'"
    return None


def _fact_error(ref: str, section: Any, fact: GoldFact) -> str | None:
    kind = ref.split("/", maxsplit=1)[0]
    checks = (
        (fact.section, _section_error),
        (fact.key, _key_error),
        (fact.anchor, _anchor_error),
    )
    for value, check in checks:
        problem = check(kind, section, value) if value is not None else None
        if problem:
            return problem
    return None


def _case_errors(
    handle: Knowledge, case: GoldCase, stem: str, policy: Policy | None
) -> "Iterator[str]":
    head = f"gold/{stem}/{case.id}"
    if case.kind in REGISTRY_KINDS:
        if stem != "registry":
            yield f"{head}: queries: file stem must be 'registry'"
        for query in case.queries:
            if len(query.country) != _ISO2_LENGTH or not query.country.isalpha():
                yield f"{head}: queries: country '{query.country}' is not two letters"
            if (
                policy is not None
                and query.technology is not None
                and policy.resolve_technology(query.technology) is None
            ):
                yield f"{head}: queries: unknown technology '{query.technology}'"
        return
    want = case.cards[0].split("/")[0]
    if stem != want:
        yield f"{head}: {case.cards[0]}: file stem must be '{want}'"
    sections: dict[str, Any] = {}
    for ref in [*case.cards, *case.must_not]:
        try:
            sections[ref] = _section(handle, ref)
        except KnowledgeError as exc:
            yield f"{head}: {ref}: {exc}"
    for fact in case.facts:
        if fact.card in sections:
            problem = _fact_error(fact.card, sections[fact.card], fact)
            if problem:
                yield f"{head}: {fact.card}: {problem}"


def case_errors(handle: Knowledge, policy: Policy | None = None) -> list[str]:
    """One line per failure, `gold/<stem>/<case id>: <card ref>: <what>`."""
    errors: list[str] = []
    seen: set[str] = set()
    for stem, case in read_cases(handle.root, handle.model):
        if case.id in seen:
            errors.append(f"gold/{stem}/{case.id}: duplicate case id")
        seen.add(case.id)
        errors.extend(_case_errors(handle, case, stem, policy))
    return errors


def _card_anchors(handle: Knowledge) -> dict[str, CardAnchor]:
    out: dict[str, CardAnchor] = {}
    anchors = handle.anchors()
    for topic in handle.topics():
        out[f"topics/{topic.id}"] = CardAnchor(anchor=anchors.get(f"topics/{topic.id}"))
    for carrier in handle.carriers():
        anchor = CardAnchor(anchor=anchors.get(f"carriers/{carrier.book}/{carrier.id}"))
        out[f"carriers/{carrier.id}"] = anchor
        out[f"carriers/{carrier.book}/{carrier.id}"] = anchor
    for method in handle.methods():
        out[f"methods/{method.id}"] = CardAnchor(
            anchor=anchors.get(f"methods/{method.id}")
        )
    for key, ref in anchors.items():
        if key.startswith("inputs/"):
            out[key] = CardAnchor(anchor=ref)
    for card in handle.data_quality_cards():
        out[f"data_quality/{card.country}"] = CardAnchor(anchor=None)
    return out


def export_gold(handle: Knowledge, policy: Policy | None = None) -> GoldExport:
    """The model's cases, card anchors and, with a policy, technology aliases,
    raising when any case is invalid."""
    errors = case_errors(handle)
    if errors:
        raise KnowledgeError("Gold case errors:\n" + "\n".join(errors))
    cases = handle.gold_cases()
    canonical = json.dumps(
        [case.model_dump(mode="json") for case in cases],
        sort_keys=True,
        separators=(",", ":"),
    )
    return GoldExport(
        model=handle.model,
        digest=hashlib.sha256(canonical.encode()).hexdigest(),
        cases=cases,
        cards=_card_anchors(handle),
        technologies=policy.technology_aliases() if policy is not None else {},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m knowledge.gold_set")
    parser.add_argument("--model", required=True, choices=get_args(Model))
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args(argv)
    handle = Knowledge.open(args.root or default_root(), args.model)
    if handle is None:
        sys.stderr.write(f"No knowledge tree under {args.root or default_root()}\n")
        return 1
    policy = Policy.open(registry_root())
    errors = case_errors(handle, policy)
    if errors:
        sys.stderr.write("\n".join(errors) + "\n")
        return 1
    sys.stdout.write(export_gold(handle, policy).model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
