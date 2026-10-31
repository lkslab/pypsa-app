"""Typed loader for the assistant's knowledge base.

The knowledge base is the zygon-knowledge tree, shipped inside the `pypsa_app`
package as the `knowledge` submodule, so the gitlink is its version pin. This
module is the one place that knows its layout and turns a slug into a parsed,
typed card:

    topics/<slug>.yaml                          Topic
    carriers/<book>/<slug>.yaml                 Carrier
    methods/<slug>.yaml | <slug>/spec.yaml     Method
    data_quality/<model>/countries/<ISO2>.yaml  DataQuality
    policy/                                     CSV tables, read by `agent.registry`

Cards are written once for several models, each under its own `models[]`
section, and every card model ignores unknown fields so the tree can grow
without breaking the app. Everything is a pure function of a root directory,
and cards are re-read on every call, with no cache, since each is a few
kilobytes and a turn reads only a handful.

`KnowledgeError` messages are model-facing, handed to the assistant verbatim,
so they name a card (`<kind>/<slug>`) or the next call to make and never carry
a filesystem path.
"""

from pathlib import Path
from typing import Any, ClassVar, Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

Model = Literal["pypsa-eur", "pypsa-earth"]
CarrierBook = Literal["generation_conversion", "demand"]
CARRIER_BOOKS: tuple[CarrierBook, ...] = get_args(CarrierBook)
Rung = Literal["L0", "L1", "L2", "L3", "L4", "L5"]

_MISSING = (
    "The knowledge base is missing from this installation. "
    "Tell the user the assistant cannot consult its knowledge cards here."
)


class KnowledgeError(Exception):
    """A card could not be resolved or the knowledge base is not installed.

    The message is model-facing and safe to show, no filesystem paths.
    """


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
        """The section for one model, or an error naming the models it covers."""
        for entry in self.models:
            if entry.model == model:
                return entry
        covered = ", ".join(entry.model for entry in self.models) or "no models"
        msg = f"{self.kind}/{self.id} has no {model} section, it covers: {covered}"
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


class NetworkAssert(_Card):
    """A check on a built network, run when its variant's rung is cited."""

    variant: str
    check: str
    stage: Literal["prepared", "solved"] | None = None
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
    asserts: list[NetworkAssert] = []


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


class DataQuality(_Card):
    """How well the model's input data covers one country."""

    country: str
    name: str
    families: dict[str, Any]
    datasets: dict[str, Any]
    fleet_evidence: dict[str, Any] | None = None
    build_evidence: dict[str, Any] | None = None
    continent: str | None = None


def is_available(root: Path | None) -> bool:
    """True when `root` holds a fetched knowledge tree."""
    return root is not None and (root / "topics").is_dir()


def policy_dir(root: Path) -> Path:
    """The policy registry's CSV tables under a knowledge root."""
    return root / "policy"


def list_topics(root: Path) -> list[Topic]:
    """Every topic card, sorted by id."""
    _require(root)
    topics = [
        _parse(Topic, _read(path, "topics", path.stem), "topics", path.stem)
        for path in sorted((root / "topics").glob("*.yaml"))
    ]
    return sorted(topics, key=lambda topic: topic.id)


def load_topic(root: Path, slug: str) -> Topic:
    """One topic card."""
    _require(root)
    base = root / "topics"
    doc = _first(base, "topics", slug, base / f"{slug}.yaml")
    if doc is None:
        msg = f"No topic '{slug}'; call list_topics"
        raise KnowledgeError(msg)
    return _parse(Topic, doc, "topics", slug)


def list_carriers(root: Path) -> list[Carrier]:
    """Every carrier card, sorted by (book, id)."""
    _require(root)
    carriers = [
        _carrier(_read(path, "carriers", path.stem), book, path.stem)
        for book in CARRIER_BOOKS
        for path in sorted((root / "carriers" / book).glob("*.yaml"))
    ]
    return sorted(carriers, key=lambda carrier: (carrier.book, carrier.id))


def load_carrier(root: Path, slug: str, book: CarrierBook | None = None) -> Carrier:
    """One carrier card, searching every book in order when none is named."""
    _require(root)
    base = root / "carriers"
    books = (
        CARRIER_BOOKS if book is None else tuple(b for b in CARRIER_BOOKS if b == book)
    )
    for candidate in books:
        doc = _first(base, "carriers", slug, base / candidate / f"{slug}.yaml")
        if doc is not None:
            return _carrier(doc, candidate, slug)
    where = f" in {book}" if book is not None else ""
    msg = f"No carrier '{slug}'{where}; call list_carriers"
    raise KnowledgeError(msg)


def _carrier(doc: dict[str, Any], book: CarrierBook, slug: str) -> Carrier:
    """A carrier card, whose book is the directory it sits in, not a field."""
    return _parse(Carrier, {**doc, "book": book}, "carriers", slug)


def list_methods(root: Path) -> list[Method]:
    """Every method spec, flat files and `<slug>/spec.yaml` alike, sorted by id."""
    _require(root)
    base = root / "methods"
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
    return sorted(methods, key=lambda method: method.id)


def load_method(root: Path, slug: str) -> Method:
    """One method spec, as a flat file or a directory's spec.yaml."""
    _require(root)
    base = root / "methods"
    doc = _first(
        base, "methods", slug, base / f"{slug}.yaml", base / slug / "spec.yaml"
    )
    if doc is None:
        msg = f"No method '{slug}'; call get_topic_card for the methods a topic names"
        raise KnowledgeError(msg)
    return _parse(Method, doc, "methods", slug)


def list_data_quality(root: Path, model: Model) -> list[DataQuality]:
    """Every country scorecard for a model, sorted by file name."""
    _require(root)
    countries = root / "data_quality" / model / "countries"
    return [
        _parse(
            DataQuality,
            _read(path, "data_quality", path.stem),
            "data_quality",
            path.stem,
        )
        for path in sorted(countries.glob("*.yaml"))
    ]


def load_data_quality(root: Path, model: Model, iso2: str) -> DataQuality:
    """A country's scorecard. The ISO2 code is case-insensitive."""
    _require(root)
    code = iso2.upper()
    countries = root / "data_quality" / model / "countries"
    doc = _first(countries, "data_quality", code, countries / f"{code}.yaml")
    if doc is None:
        msg = f"No data quality card for {code} in {model}"
        raise KnowledgeError(msg)
    return _parse(DataQuality, doc, "data_quality", code)


def _method_slug(path: Path) -> str:
    return path.parent.name if path.name == "spec.yaml" else path.stem


def _require(root: Path) -> None:
    """Raise the missing-installation error unless `root` holds a tree."""
    if not is_available(root):
        raise KnowledgeError(_MISSING)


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

    Candidates are built by interpolating a slug, and slugs arrive as
    model-chosen tool arguments. Anything that lands outside `base` is a miss
    rather than a read.
    """
    for path in paths:
        if not _within(base, path):
            continue
        if path.is_file():
            return _read(path, kind, slug)
    return None


def _within(base: Path, path: Path) -> bool:
    """True when path really sits inside base.

    A slug can attempt three escapes, `..` segments, an absolute slug (which
    makes pathlib's `/` discard the base outright), or a symlink pointing out
    of the tree. Resolving both sides settles the last two. The `..` case is
    rejected outright rather than resolved, since a card path that walks up
    and back down is a malformed slug either way.
    """
    if ".." in path.parts:
        return False
    try:
        return path.resolve().is_relative_to(base.resolve())
    except OSError:
        return False


def _read(path: Path, kind: str, slug: str) -> dict[str, Any]:
    """Parse a card file into a mapping, or raise a malformed-card error."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        msg = f"The knowledge card '{kind}/{slug}' is malformed and cannot be read"
        raise KnowledgeError(msg) from exc
    if not isinstance(doc, dict):
        msg = f"The knowledge card '{kind}/{slug}' is malformed"
        raise KnowledgeError(msg)
    return doc
