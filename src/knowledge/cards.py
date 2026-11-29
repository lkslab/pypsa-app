"""Typed reader for the assistant's knowledge cards.

The one module that knows the knowledge tree's layout and turns a slug into a
typed card, through a `Knowledge` handle bound to a root and a model:

    topics/<slug>.yaml                          Topic
    carriers/<book>/<slug>.yaml                 Carrier
    methods/<slug>.yaml | <slug>/spec.yaml     Method
    inputs/<slug>.yaml                          InputFigures
    data_quality/<model>/countries/<ISO2>.yaml  DataQuality
    policy/                                     CSV tables, read by `knowledge.policy`

Cards are re-read on every call, with no cache.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Literal, Self, get_args

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from knowledge.errors import KnowledgeError

Model = Literal["pypsa-eur", "pypsa-earth"]
MODELS: tuple[Model, ...] = get_args(Model)
CarrierBook = Literal["generation_conversion", "demand"]
CARRIER_BOOKS: tuple[CarrierBook, ...] = get_args(CarrierBook)
Rung = Literal["L0", "L1", "L2", "L3", "L4", "L5"]

_ISO2_LENGTH = 2

# libyaml parses a card about ten times faster than the pure-Python loader,
# which matters once the card index reads every card on a turn's first request.
_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _Card(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class VersionAnchor(_Card):
    """The workflow commit a card was written against."""

    ref: str
    date: str


class MethodRef(_Card):
    """A method a topic leans on, and what it is for here."""

    id: str
    role: str = ""


class PlotRef(_Card):
    """A plot a topic cites by id, and what it shows here."""

    id: str
    role: str = ""


class _Sectioned(_Card):
    """A card with one `models[]` section per model it covers."""

    kind: ClassVar[str]
    id: str
    models: list[Any]

    def section(self, model: Model) -> Any:
        """The section for one model, or an error that stops the carry-over."""
        for entry in self.models:
            if entry.model == model:
                return entry
        covered = ", ".join(entry.model for entry in self.models) or "no models"
        msg = (
            f"{self.kind}/{self.id} has no {model} section, it covers: {covered}. "
            f"Do not carry it over to {model}."
        )
        raise KnowledgeError(msg)


class TopicSection(_Card):
    """A topic as it applies to one model."""

    model: Model
    approach: str
    trade_offs: list[str]
    limitations: list[str]
    methods: list[MethodRef] = []
    defaults: list[dict[str, Any]] = []
    plots: list[PlotRef] = []
    version_anchor: VersionAnchor | None = None


class Topic(_Sectioned):
    """A study question and how each model answers it."""

    kind: ClassVar[str] = "topics"

    title: str
    question: str
    when_to_use: list[str]
    models: list[TopicSection]

    def section(self, model: Model) -> TopicSection:
        """The section for one model."""
        section: TopicSection = super().section(model)
        return section


class Lever(_Card):
    """One config key that moves a carrier."""

    key: str
    effect: str = ""
    default: str | None = None
    provenance: str = ""


class BoundaryRung(_Card):
    """A variant of a carrier and the rung of the ladder it sits on."""

    variant: str
    rung: Rung
    note: str = ""


class CarrierSection(_Card):
    """A carrier as it applies to one model."""

    model: Model
    version_anchor: VersionAnchor
    out_of_box: dict[str, Any]
    levers: list[Lever]
    boundary: list[BoundaryRung]
    where: list[dict[str, Any]] = []
    data_dependencies: list[Any] = []
    demand_dimensions: dict[str, Any] | None = None


class Carrier(_Sectioned):
    """A technology or demand the model can carry, with its levers and ladder."""

    kind: ClassVar[str] = "carriers"

    book: CarrierBook
    title: str
    summary: str
    when_to_use: list[str]
    models: list[CarrierSection]

    def section(self, model: Model) -> CarrierSection:
        """The section for one model."""
        section: CarrierSection = super().section(model)
        return section


class MethodSection(_Card):
    """A method as it applies to one model."""

    model: Model
    version_anchor: VersionAnchor | None = None
    execution: list[Any] = []
    invalidates: list[str] = []
    budget: dict[str, Any] = {}
    success_metric: list[dict[str, Any]] = []


class Method(_Sectioned):
    """An analysis the assistant can run on a network."""

    kind: ClassVar[str] = "methods"

    title: str
    family: str = ""
    what: str
    when_to_use: list[str]
    notes: str = ""
    models: list[MethodSection]

    def section(self, model: Model) -> MethodSection:
        """The section for one model."""
        section: MethodSection = super().section(model)
        return section


class InputFile(_Card):
    """A project file worth drawing, and the query that draws it."""

    path: str
    source: Literal["grid", "geometry", "table"]
    shows: str
    question: str
    query: dict[str, Any]


class InputFiguresSection(_Card):
    """The input files of one model."""

    model: Model
    version_anchor: VersionAnchor
    files: list[InputFile]


class InputFigures(_Sectioned):
    """The input files a model's runs carry, with the figure each one answers."""

    kind: ClassVar[str] = "inputs"

    title: str
    models: list[InputFiguresSection]

    def section(self, model: Model) -> InputFiguresSection:
        """The section for one model."""
        section: InputFiguresSection = super().section(model)
        return section


class DataQuality(_Card):
    """How well the model's input data covers one country."""

    country: str
    name: str
    families: dict[str, Any]
    datasets: dict[str, Any]
    fleet_evidence: dict[str, Any] | None = None
    build_evidence: dict[str, Any] | None = None
    continent: str | None = None


@dataclass(frozen=True)
class Knowledge:
    """The knowledge tree under `root`, read for one `model`."""

    root: Path
    model: Model

    @classmethod
    def open(cls, root: Path | None, model: Model | None) -> Self | None:
        """A handle, or None without a model or a fetched tree under `root`."""
        if root is None or model is None or not (root / "topics").is_dir():
            return None
        return cls(root, model)

    def topics(self) -> list[Topic]:
        """Every topic card the model covers, sorted by id."""
        topics = [
            _parse(Topic, _read(path, "topics", path.stem), "topics", path.stem)
            for path in sorted((self.root / "topics").glob("*.yaml"))
        ]
        return sorted(
            (t for t in topics if self._covers(t)), key=lambda topic: topic.id
        )

    def topic(self, slug: str) -> tuple[Topic, TopicSection]:
        """One topic card and the model's section of it."""
        base = self.root / "topics"
        doc = _first(base, "topics", slug, base / f"{slug}.yaml")
        if doc is None:
            msg = f"No topic '{slug}'; call list_topics"
            raise KnowledgeError(msg)
        topic = _parse(Topic, doc, "topics", slug)
        return topic, topic.section(self.model)

    def carriers(self) -> list[Carrier]:
        """Every carrier card the model covers, sorted by (book, id)."""
        carriers = [
            _carrier(_read(path, "carriers", path.stem), book, path.stem)
            for book in CARRIER_BOOKS
            for path in sorted((self.root / "carriers" / book).glob("*.yaml"))
        ]
        return sorted(
            (c for c in carriers if self._covers(c)),
            key=lambda carrier: (carrier.book, carrier.id),
        )

    def carrier(
        self, slug: str, book: CarrierBook | None = None
    ) -> tuple[Carrier, CarrierSection]:
        """One carrier card and the model's section, searching all books if no book."""
        base = self.root / "carriers"
        books = (
            CARRIER_BOOKS
            if book is None
            else tuple(b for b in CARRIER_BOOKS if b == book)
        )
        for candidate in books:
            doc = _first(base, "carriers", slug, base / candidate / f"{slug}.yaml")
            if doc is not None:
                carrier = _carrier(doc, candidate, slug)
                return carrier, carrier.section(self.model)
        where = f" in {book}" if book is not None else ""
        msg = f"No carrier '{slug}'{where}; call list_carriers"
        raise KnowledgeError(msg)

    def methods(self) -> list[Method]:
        """Every method spec the model covers, sorted by id."""
        base = self.root / "methods"
        paths = [*base.glob("*.yaml"), *base.glob("*/spec.yaml")]
        methods = [
            _parse(
                Method,
                _read(path, "methods", _method_slug(path)),
                "methods",
                _method_slug(path),
            )
            for path in paths
        ]
        return sorted(
            (m for m in methods if self._covers(m)), key=lambda method: method.id
        )

    def method(self, slug: str) -> tuple[Method, MethodSection]:
        """One method spec and the model's section."""
        base = self.root / "methods"
        doc = _first(
            base, "methods", slug, base / f"{slug}.yaml", base / slug / "spec.yaml"
        )
        if doc is None:
            msg = (
                f"No method '{slug}'; call get_topic_card for the methods a topic names"
            )
            raise KnowledgeError(msg)
        method = _parse(Method, doc, "methods", slug)
        return method, method.section(self.model)

    def input_files(self) -> list[InputFile]:
        """The model's input files over every inputs card, sorted by card id."""
        return [
            file
            for card in self._input_cards()
            for file in card.section(self.model).files
        ]

    def data_quality_cards(self) -> list[DataQuality]:
        """Every country scorecard for the model, sorted by file name."""
        countries = self._countries()
        return [
            _parse(
                DataQuality,
                _read(path, "data_quality", path.stem),
                "data_quality",
                path.stem,
            )
            for path in sorted(countries.glob("*.yaml"))
        ]

    def data_quality(self, iso2: str) -> DataQuality:
        """A country's scorecard, by case-insensitive ISO2 code."""
        code = iso2.strip()
        if len(code) != _ISO2_LENGTH or not code.isalpha():
            msg = (
                f"Pass a two-letter ISO 3166-1 country code, not {iso2!r} "
                "(Germany is DE, Nigeria is NG)."
            )
            raise KnowledgeError(msg)
        code = code.upper()
        countries = self._countries()
        doc = _first(countries, "data_quality", code, countries / f"{code}.yaml")
        if doc is None:
            msg = f"No data quality card for {code} in {self.model}"
            raise KnowledgeError(msg)
        return _parse(DataQuality, doc, "data_quality", code)

    def anchors(self) -> dict[str, str]:
        """The `version_anchor.ref` of the model's section per card id."""
        out: dict[str, str] = {}
        for topic in self.topics():
            _anchor(out, f"topics/{topic.id}", topic.section(self.model))
        for carrier in self.carriers():
            key = f"carriers/{carrier.book}/{carrier.id}"
            _anchor(out, key, carrier.section(self.model))
        for method in self.methods():
            _anchor(out, f"methods/{method.id}", method.section(self.model))
        for card in self._input_cards():
            _anchor(out, f"inputs/{card.id}", card.section(self.model))
        return out

    def _input_cards(self) -> list[InputFigures]:
        cards = [
            _parse(InputFigures, _read(path, "inputs", path.stem), "inputs", path.stem)
            for path in (self.root / "inputs").glob("*.yaml")
        ]
        return sorted((c for c in cards if self._covers(c)), key=lambda card: card.id)

    def _covers(self, card: _Sectioned) -> bool:
        return any(entry.model == self.model for entry in card.models)

    def _countries(self) -> Path:
        return self.root / "data_quality" / self.model / "countries"


def _anchor(out: dict[str, str], key: str, section: Any) -> None:
    if section.version_anchor is not None:
        out[key] = section.version_anchor.ref


def _carrier(doc: dict[str, Any], book: CarrierBook, slug: str) -> Carrier:
    """A carrier card, whose book is the directory it sits in, not a field."""
    return _parse(Carrier, {**doc, "book": book}, "carriers", slug)


def _method_slug(path: Path) -> str:
    return path.parent.name if path.name == "spec.yaml" else path.stem


def _parse[C: _Card](cls: type[C], doc: dict[str, Any], kind: str, slug: str) -> C:
    """A card as its model, or an error naming the card and the bad fields."""
    try:
        return cls.model_validate(doc)
    except ValidationError as exc:
        locs = ", ".join(
            dict.fromkeys(
                ".".join(str(part) for part in e["loc"]) for e in exc.errors()
            )
        )
        msg = f"The knowledge card '{kind}/{slug}' is missing or mistypes {locs}"
        raise KnowledgeError(msg) from exc


def _first(base: Path, kind: str, slug: str, *paths: Path) -> dict[str, Any] | None:
    """The first path under `base` that exists as a card, else None.

    Slugs are model-chosen, so a path outside `base` is a miss, not a read.
    """
    for path in paths:
        if not _within(base, path):
            continue
        if path.is_file():
            return _read(path, kind, slug)
    return None


def _within(base: Path, path: Path) -> bool:
    """True when path really sits inside base, after symlinks and absolute slugs."""
    if ".." in path.parts:
        return False
    try:
        return path.resolve().is_relative_to(base.resolve())
    except OSError:
        return False


def _read(path: Path, kind: str, slug: str) -> dict[str, Any]:
    """Parse a card file into a mapping, or raise a malformed-card error."""
    try:
        doc = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506
    except (OSError, yaml.YAMLError) as exc:
        msg = f"The knowledge card '{kind}/{slug}' is malformed and cannot be read"
        raise KnowledgeError(msg) from exc
    if not isinstance(doc, dict):
        msg = f"The knowledge card '{kind}/{slug}' is malformed"
        raise KnowledgeError(msg)
    return doc
