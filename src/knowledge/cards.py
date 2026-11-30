"""Typed reader for the assistant's knowledge cards.

The one module that knows the knowledge tree's layout and turns a slug into a
typed card, through a `Knowledge` handle bound to a root and a model:

    topics/<slug>.md                            Topic
    carriers/<book>/<slug>.md                   Carrier
    methods/<slug>.md                           Method
    inputs/<slug>.yaml                          InputFigures
    data_quality/<model>/countries/<ISO2>.yaml  DataQuality
    gold/<card kind>.yaml                       GoldCase
    policy/                                     CSV tables, read by `knowledge.policy`

Topics, carriers and methods are markdown, a `---` YAML frontmatter block, then
one `## <model id>` heading per `models[]` entry, each holding the card kind's
`###` sections in order (`TOPIC_SECTIONS`, `CARRIER_SECTIONS`,
`METHOD_SECTIONS`). Headings inside code fences are text. Cards are re-read on
every call, with no cache.
"""

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self, get_args

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from knowledge.errors import KnowledgeError

if TYPE_CHECKING:
    from knowledge.gold import GoldCase

Model = Literal["pypsa-eur", "pypsa-earth"]
MODELS: tuple[Model, ...] = get_args(Model)
CarrierBook = Literal["generation_conversion", "demand"]
CARRIER_BOOKS: tuple[CarrierBook, ...] = get_args(CarrierBook)
Rung = Literal["L0", "L1", "L2", "L3", "L4", "L5"]

TOPIC_SECTIONS = ("Approach", "Trade-offs", "Limitations")
CARRIER_SECTIONS = ("Approach", "Mechanism", "Not covered")
METHOD_SECTIONS = ("What", "Notes")

_ISO2_LENGTH = 2
_FENCES = ("```", "~~~")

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

    def prose(self, model: Model) -> dict[str, str]:
        """The model's markdown sections by heading, or the carry-over error."""
        self.section(model)
        body: dict[Model, dict[str, str]] = getattr(self, "body", {})
        return body[model]


class TopicSection(_Card):
    """A topic as it applies to one model."""

    model: Model
    methods: list[MethodRef] = []
    defaults: list[dict[str, Any]] = []
    plots: list[PlotRef] = []
    version_anchor: VersionAnchor | None = None


class TopicFrontmatter(_Sectioned):
    """The YAML header of a topic card."""

    kind: ClassVar[str] = "topics"

    title: str
    question: str
    when_to_use: list[str]
    models: list[TopicSection]

    def section(self, model: Model) -> TopicSection:
        """The section for one model."""
        section: TopicSection = super().section(model)
        return section


class Topic(TopicFrontmatter):
    """A study question and how each model answers it."""

    body: dict[Model, dict[str, str]]
    text: str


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


class OutOfBox(_Card):
    """Where a carrier's out-of-the-box wiring comes from."""

    provenance: str = ""


class CarrierSection(_Card):
    """A carrier as it applies to one model."""

    model: Model
    version_anchor: VersionAnchor
    out_of_box: OutOfBox = OutOfBox()
    levers: list[Lever]
    boundary: list[BoundaryRung]
    where: list[dict[str, Any]] = []
    data_dependencies: list[Any] = []
    demand_dimensions: dict[str, Any] | None = None


class CarrierFrontmatter(_Sectioned):
    """The YAML header of a carrier card."""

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


class Carrier(CarrierFrontmatter):
    """A technology or demand the model can carry, with its levers and ladder."""

    body: dict[Model, dict[str, str]]
    text: str


class MethodSection(_Card):
    """A method as it applies to one model."""

    model: Model
    version_anchor: VersionAnchor | None = None
    execution: list[Any] = []
    invalidates: list[str] = []
    budget: dict[str, Any] = {}
    success_metric: list[dict[str, Any]] = []


class MethodFrontmatter(_Sectioned):
    """The YAML header of a method card."""

    kind: ClassVar[str] = "methods"

    title: str
    family: str = ""
    when_to_use: list[str]
    models: list[MethodSection]

    def section(self, model: Model) -> MethodSection:
        """The section for one model."""
        section: MethodSection = super().section(model)
        return section


class Method(MethodFrontmatter):
    """An analysis the assistant can run on a network."""

    body: dict[Model, dict[str, str]]
    text: str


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
            _card(Topic, path, "topics", path.stem, TOPIC_SECTIONS)
            for path in sorted((self.root / "topics").glob("*.md"))
        ]
        return sorted(
            (t for t in topics if self._covers(t)), key=lambda topic: topic.id
        )

    def topic(self, slug: str) -> tuple[Topic, TopicSection]:
        """One topic card and the model's section of it."""
        base = self.root / "topics"
        path = _first(base, base / f"{slug}.md")
        if path is None:
            msg = f"No topic '{slug}'; call list_topics"
            raise KnowledgeError(msg)
        topic = _card(Topic, path, "topics", slug, TOPIC_SECTIONS)
        return topic, topic.section(self.model)

    def carriers(self) -> list[Carrier]:
        """Every carrier card the model covers, sorted by (book, id)."""
        carriers = [
            _carrier(path, book, path.stem)
            for book in CARRIER_BOOKS
            for path in sorted((self.root / "carriers" / book).glob("*.md"))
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
            path = _first(base, base / candidate / f"{slug}.md")
            if path is not None:
                carrier = _carrier(path, candidate, slug)
                return carrier, carrier.section(self.model)
        where = f" in {book}" if book is not None else ""
        msg = f"No carrier '{slug}'{where}; call list_carriers"
        raise KnowledgeError(msg)

    def methods(self) -> list[Method]:
        """Every method spec the model covers, sorted by id."""
        methods = [
            _card(Method, path, "methods", path.stem, METHOD_SECTIONS)
            for path in (self.root / "methods").glob("*.md")
        ]
        return sorted(
            (m for m in methods if self._covers(m)), key=lambda method: method.id
        )

    def method(self, slug: str) -> tuple[Method, MethodSection]:
        """One method spec and the model's section."""
        base = self.root / "methods"
        path = _first(base, base / f"{slug}.md")
        if path is None:
            msg = (
                f"No method '{slug}'; call get_topic_card for the methods a topic names"
            )
            raise KnowledgeError(msg)
        method = _card(Method, path, "methods", slug, METHOD_SECTIONS)
        return method, method.section(self.model)

    def input_files(self) -> list[InputFile]:
        """The model's input files over every inputs card, sorted by card id."""
        return [
            file
            for card in self.input_cards()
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
        path = _first(countries, countries / f"{code}.yaml")
        if path is None:
            msg = f"No data quality card for {code} in {self.model}"
            raise KnowledgeError(msg)
        return _parse(
            DataQuality, _read(path, "data_quality", code), "data_quality", code
        )

    def gold_cases(self) -> "list[GoldCase]":
        """The gold cases of the model, sorted by id."""
        from knowledge.gold import read_cases  # noqa: PLC0415

        return [case for _, case in read_cases(self.root, self.model)]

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
        for card in self.input_cards():
            _anchor(out, f"inputs/{card.id}", card.section(self.model))
        return out

    def input_cards(self) -> list[InputFigures]:
        """Every inputs card the model covers, sorted by id."""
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


_MIN_ANCHOR_CITE = 7


def anchor_matches(ref: str, cited: str) -> bool:
    """Whether a cited commit names the anchor `ref`: a prefix either way, 7+ chars."""
    return len(cited) >= _MIN_ANCHOR_CITE and (
        ref.startswith(cited) or cited.startswith(ref)
    )


def default_root() -> Path:
    """The knowledge tree shipped with the package."""
    return Path(str(resources.files("knowledge") / "base"))


def _carrier(path: Path, book: CarrierBook, slug: str) -> Carrier:
    """A carrier card, whose book is the directory it sits in, not a field."""
    return _card(Carrier, path, "carriers", slug, CARRIER_SECTIONS, {"book": book})


def _card[C: Topic | Carrier | Method](
    cls: type[C],
    path: Path,
    kind: str,
    slug: str,
    sections: tuple[str, ...],
    extra: dict[str, Any] | None = None,
) -> C:
    """A markdown card: validated frontmatter, its body split by model, its text."""
    label = f"{kind}/{slug}"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"The knowledge card '{label}' is malformed and cannot be read"
        raise KnowledgeError(msg) from exc
    head, body_lines = _split(text, label)
    frontmatter: type[_Sectioned] = cls.__bases__[0]  # the `*Frontmatter` model
    header = _parse(frontmatter, {**head, **(extra or {})}, kind, slug)
    if header.id != slug:
        msg = f"The knowledge card '{label}' has id '{header.id}', not '{slug}'"
        raise KnowledgeError(msg)
    covered = [entry.model for entry in header.models]
    for model in dict.fromkeys(covered):
        if covered.count(model) > 1:
            msg = f"The knowledge card '{label}' has two sections for {model}"
            raise KnowledgeError(msg)
    body = _body(body_lines, label, sections, covered)
    return _parse(
        cls, {**head, **(extra or {}), "body": body, "text": text}, kind, slug
    )


def _split(text: str, label: str) -> tuple[dict[str, Any], list[str]]:
    """The frontmatter mapping and the lines after it."""
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        msg = f"The knowledge card '{label}' has no frontmatter, it must start with ---"
        raise KnowledgeError(msg)
    end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), 0)
    if not end:
        msg = f"The knowledge card '{label}' has frontmatter that is not closed by ---"
        raise KnowledgeError(msg)
    try:
        head = yaml.load("\n".join(lines[1:end]), Loader=_Loader)  # noqa: S506
    except yaml.YAMLError as exc:
        msg = f"The knowledge card '{label}' is malformed and cannot be read"
        raise KnowledgeError(msg) from exc
    if not isinstance(head, dict):
        msg = f"The knowledge card '{label}' is malformed"
        raise KnowledgeError(msg)
    return head, lines[end + 1 :]


def _body(
    lines: list[str], label: str, required: tuple[str, ...], covered: list[Model]
) -> dict[str, dict[str, str]]:
    """Model -> heading -> markdown, with every format rule checked."""
    parsed = _headings(lines, label)
    for name in parsed:
        if name not in covered:
            msg = (
                f"The knowledge card '{label}' has a '## {name}' section "
                "without a frontmatter entry"
            )
            raise KnowledgeError(msg)
    for name in covered:
        if name not in parsed:
            msg = f"The knowledge card '{label}' has no '## {name}' section"
            raise KnowledgeError(msg)
    for name, sections in parsed.items():
        _check_sections(label, name, [h for h, _ in sections], required)
    return {
        name: {h: "\n".join(text).strip() for h, text in sections}
        for name, sections in parsed.items()
    }


def _headings(lines: list[str], label: str) -> dict[str, list[tuple[str, list[str]]]]:
    """Model -> [(heading, lines)] in file order, ignoring headings in fences."""
    parsed: dict[str, list[tuple[str, list[str]]]] = {}
    fenced = False
    model: str | None = None
    for line in lines:
        if line.lstrip().startswith(_FENCES):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            model = line[3:].strip()
            if model in parsed:
                msg = f"The knowledge card '{label}' has two sections for {model}"
                raise KnowledgeError(msg)
            parsed[model] = []
            continue
        elif not fenced and line.startswith("### "):
            if model is None:
                msg = f"The knowledge card '{label}' has a section before any model"
                raise KnowledgeError(msg)
            parsed[model].append((line[4:].strip(), []))
            continue
        if line.strip() and (model is None or not parsed[model]):
            where = "before the first model heading" if model is None else model
            msg = f"The knowledge card '{label}' has text outside a section, {where}"
            raise KnowledgeError(msg)
        if model is not None and parsed[model]:
            parsed[model][-1][1].append(line)
    return parsed


def _check_sections(
    label: str, model: str, got: list[str], required: tuple[str, ...]
) -> None:
    if tuple(got) == required:
        return
    want = ", ".join(required)
    missing = [h for h in required if h not in got]
    extra = [h for h in got if h not in required or got.count(h) > 1]
    if missing:
        what = f"is missing section '{missing[0]}'"
    elif extra:
        what = f"has the extra section '{extra[0]}'"
    else:
        what = "has its sections out of order"
    msg = (
        f"The knowledge card '{label}' {what} under {model}; "
        f"it needs exactly {want}, in that order, and has {', '.join(got) or 'none'}"
    )
    raise KnowledgeError(msg)


def _parse[C: _Card](cls: type[C], doc: dict[str, Any], kind: str, slug: str) -> C:
    """A card as its model, or an error naming the card and the bad fields."""
    try:
        return cls.model_validate(doc)
    except ValidationError as exc:
        msg = f"The knowledge card '{kind}/{slug}' is missing or mistypes {_locs(exc)}"
        raise KnowledgeError(msg) from exc


def _locs(exc: ValidationError) -> str:
    """The distinct field paths a validation error names."""
    return ", ".join(
        dict.fromkeys(".".join(str(part) for part in e["loc"]) for e in exc.errors())
    )


def _first(base: Path, *paths: Path) -> Path | None:
    """The first path under `base` that exists as a card, else None.

    Slugs are model-chosen, so a path outside `base` is a miss, not a read.
    """
    for path in paths:
        if _within(base, path) and path.is_file():
            return path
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
