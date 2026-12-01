"""Gold cases: questions with the cards, facts and queries a good answer rests on.

Cases live in `models/<id>/gold/<card kind>.yaml` and, for every model,
`general/gold/<card kind>.yaml`, a `cases:` list per file. A case has no model,
the directory implies it, and a fact has no anchor, the model's pin stands for it.
The package owns the format and its validation, so the retrieval bench only
reads the JSON export (`python -m knowledge.gold_set`).
"""

from pathlib import Path
from typing import Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from knowledge.cards import _locs, _read
from knowledge.errors import KnowledgeError
from knowledge.policy import Table

CaseKind = Literal[
    "lookup",
    "capability",
    "trade-off",
    "registry-filter",
    "registry-aggregate",
    "citation",
    "input-figure",
    "data-quality",
]
CASE_KINDS: tuple[CaseKind, ...] = get_args(CaseKind)
REGISTRY_KINDS: tuple[CaseKind, ...] = ("registry-filter", "registry-aggregate")
CardKind = Literal["topics", "carriers", "methods", "inputs", "data_quality"]


class _Gold(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GoldFact(_Gold):
    """One fact an answer must state, tied to a card section or key."""

    card: str | None = None
    section: str | None = None
    key: str | None = None
    claim: str

    @model_validator(mode="after")
    def _anchored(self) -> Self:
        if self.card is None:
            if self.section or self.key:
                msg = "a fact without a card sets no section or key"
                raise ValueError(msg)
        elif (self.section is None) == (self.key is None):
            msg = f"the fact on {self.card} sets exactly one of section or key"
            raise ValueError(msg)
        return self


class RegistryQuery(_Gold):
    """One policy registry lookup a registry case expects."""

    table: Table
    country: str
    year: int | None = None
    technology: str | None = None
    scenario: str | None = None


class GoldCase(_Gold):
    """A question and what a correct, grounded answer to it contains."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    kind: CaseKind
    tier: Literal["regression", "capability"] = "capability"
    question: str
    cards: list[str] = []
    must_not: list[str] = []
    facts: list[GoldFact] = []
    units: list[str] = []
    queries: list[RegistryQuery] = []

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if self.kind in REGISTRY_KINDS:
            if not self.queries:
                msg = f"the {self.kind} case needs at least one query"
                raise ValueError(msg)
            if self.cards or self.must_not or any(f.card for f in self.facts):
                msg = f"the {self.kind} case sets no cards, must_not or card facts"
                raise ValueError(msg)
            return self
        if not self.cards:
            msg = f"the {self.kind} case needs at least one card"
            raise ValueError(msg)
        if self.queries:
            msg = f"the {self.kind} case sets no queries"
            raise ValueError(msg)
        for fact in self.facts:
            if fact.card is not None and fact.card not in self.cards:
                msg = f"the fact card {fact.card} is not among the case's cards"
                raise ValueError(msg)
        return self


class GoldFile(_Gold):
    """One `gold/<card kind>.yaml` file."""

    cases: list[GoldCase]


def read_cases(root: Path, model: str | None) -> list[tuple[str, GoldCase]]:
    """The (file stem, case) pairs of the model's gold and `general/gold`, by id."""
    bases = [root / "general" / "gold"]
    if model is not None:
        bases.insert(0, root / "models" / model / "gold")
    found: list[tuple[str, GoldCase]] = []
    for base in bases:
        for path in sorted(base.glob("*.yaml")):
            doc = _read(path, "gold", path.stem)
            try:
                parsed = GoldFile.model_validate(doc)
            except ValidationError as exc:
                msg = (
                    f"The gold file 'gold/{path.stem}.yaml' is missing or mistypes "
                    f"{_locs(exc)}"
                )
                raise KnowledgeError(msg) from exc
            found.extend((path.stem, c) for c in parsed.cases)
    return sorted(found, key=lambda pair: pair[1].id)
