"""Typed reader for the assistant's knowledge cards.

The one module that knows the knowledge tree's layout and turns a slug into a
typed card, through a `Knowledge` handle bound to a root, a model and its pin.
A root holds the general cards every model shares and one directory per model:

    general/topics/<slug>.md                    TopicFrontmatter (with the
                                                quantities, user inputs and
                                                deliverables of its answer), concept
    general/carriers/<book>/<slug>.md           CarrierFrontmatter, concept
    general/methods/<slug>.md                   MethodFrontmatter, concept
    general/gold/<card kind>.yaml               GoldCase, optional
    models/<id>/model.yaml                      Manifest, read by `knowledge.registry`
    models/<id>/{topics,carriers/<book>,methods}/<slug>.md
                                                TopicSection, CarrierSection,
                                                MethodSection
    models/<id>/inputs/<slug>.yaml              InputFigures
    models/<id>/data_quality/countries/<ISO2>.yaml
                                                DataQuality
    models/<id>/gold/<card kind>.yaml           GoldCase
    models/<id>/configs/<config>.yaml           ConfigEntry, read by `knowledge.runs`
    models/<id>/runs/<run name>.yaml            RunEntry, read by `knowledge.runs`
    general/quantities.yaml                     QuantityFile, by `knowledge.quantities`
    models/<id>/quantities.yaml                 RecipeFile, by `knowledge.quantities`
    models/<id>/context/*.md                    free notes, in file-name order
    policy/                                     CSV tables, read by `knowledge.policy`

A general card is a `---` YAML frontmatter block and a body that is empty or one
`## Concept` section. A model card has the model's section fields as
frontmatter (which may be empty) and one `##` heading per name in
`TOPIC_SECTIONS`, `CARRIER_SECTIONS` or `METHOD_SECTIONS`, in order. Headings
inside code fences are text. Every model card has a general twin at the same
relative path. Cards are re-read on every call, with no cache.
"""

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self, get_args, overload

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from knowledge.errors import KnowledgeError

if TYPE_CHECKING:
    from knowledge.gold import GoldCase
    from knowledge.quantities import Quantity, Recipe, RecipeFile
    from knowledge.runs import ConfigEntry, RunEntry

CarrierBook = Literal["generation_conversion", "demand"]
CARRIER_BOOKS: tuple[CarrierBook, ...] = get_args(CarrierBook)
Rung = Literal["L0", "L1", "L2", "L3", "L4", "L5"]
Across = Literal["horizon", "weather_year", "region", "run"]

TOPIC_SECTIONS = ("Approach", "Trade-offs", "Limitations")
CARRIER_SECTIONS = ("Approach", "Mechanism", "Not covered")
METHOD_SECTIONS = ("What", "Notes")
CONCEPT = "Concept"

_ISO2_LENGTH = 2
_FENCES = ("```", "~~~")
_FRONTMATTER_FENCE = "---"

# libyaml parses a card about ten times faster than the pure-Python loader,
# which matters once the card index reads every card on a turn's first request.
_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _Card(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class MethodRef(_Card):
    """A method a topic leans on, and what it is for here."""

    id: str
    role: str = ""


class PlotRef(_Card):
    """A plot a topic cites by id, and what it shows here."""

    id: str
    role: str = ""
    query: dict[str, Any] | None = None
    params: dict[str, Any] | None = None


class QuestionOption(_Card):
    """One answer to a topic's question, and the methods it brings in."""

    value: str
    label: str
    detail: str = ""
    default: bool = False
    methods: list[str] = []


class Question(_Card):
    """A choice a topic asks the user to make."""

    key: str
    question: str
    options: list[QuestionOption] = []


class QuantityRef(_Card):
    """A quantity that answers a topic, and the dimensions to use in full."""

    id: str
    role: str = ""
    across: list[Across] = []


class InputOption(_Card):
    """One answer to a choice input."""

    value: str
    label: str
    detail: str | None = None
    default: bool = False


class InputPreset(_Card):
    """One offered value of a number input."""

    value: float
    tag: str | None = None


class InputField(_Card):
    """One named number of a number input that asks for several."""

    name: str
    label: str
    default: float | None = None


class UserInput(_Card):
    """Something only the user knows, shaped like the question card that asks it.

    A choice has `options`; a number has one `default`, with `presets` when
    several values are worth offering, or named `fields`; a text has `readings`.
    """

    kind: Literal["choice", "number", "text"]
    key: str
    question: str
    hint: str | None = None
    options: list[InputOption] = []
    multiple: bool = False
    presets: list[InputPreset] = []
    fields: list[InputField] = []
    default: float | None = None
    unit: str | None = None
    readings: list[str] = []
    source: str = ""

    @model_validator(mode="after")
    def _fields_fit_the_kind(self) -> Self:
        number = bool(self.presets or self.fields or self.unit) or (
            self.default is not None
        )
        misplaced = {
            "choice": number or bool(self.readings),
            "number": bool(self.options or self.multiple or self.readings),
            "text": number or bool(self.options or self.multiple),
        }[self.kind]
        if misplaced:
            msg = f"user input '{self.key}' has fields of another kind than {self.kind}"
            raise ValueError(msg)
        if self.kind == "choice" and not self.options:
            msg = f"user input '{self.key}' is a choice without options"
            raise ValueError(msg)
        return self


class ChartSpec(_Card):
    """How a deliverable's table is drawn: the table chart's form and query."""

    form: Literal["bar", "stacked_bar", "line", "area", "heatmap"] = "bar"
    query: dict[str, Any]
    facet: str | None = None


class Deliverable(_Card):
    """A figure or table a topic's answer consists of.

    A figure is drawn from networks by a chart `preset`, or from a CSV `file`
    under `analysis/` by its `chart`. A table is the `columns` of a `file`.
    """

    id: str
    kind: Literal["figure", "table"]
    title: str
    shows: str
    quantities: list[str] = []
    preset: str | None = None
    file: str | None = None
    chart: ChartSpec | None = None
    columns: list[str] = []

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if self.kind == "figure":
            from_file = self.file is not None and self.chart is not None
            partial = (self.file is None) != (self.chart is None)
            if partial or from_file == (self.preset is not None) or self.columns:
                msg = (
                    f"figure '{self.id}' needs exactly one of `preset` or "
                    "`file` with `chart`, and no `columns`"
                )
                raise ValueError(msg)
        elif self.file is None or not self.columns or self.preset or self.chart:
            msg = f"table '{self.id}' needs `file` and `columns`, and nothing else"
            raise ValueError(msg)
        return self


class TopicFrontmatter(_Card):
    """The YAML header of a general topic card."""

    id: str
    title: str
    question: str
    when_to_use: list[str]
    analysis: str | None = None
    quantities: list[QuantityRef] = []
    user_inputs: list[UserInput] = []
    deliverables: list[Deliverable] = []

    @model_validator(mode="after")
    def _ids_are_unique_and_known(self) -> Self:
        for what, ids in (
            ("quantity", [q.id for q in self.quantities]),
            ("user input", [u.key for u in self.user_inputs]),
            ("deliverable", [d.id for d in self.deliverables]),
        ):
            twice = sorted({i for i in ids if ids.count(i) > 1})
            if twice:
                msg = f"{what} listed twice: {', '.join(twice)}"
                raise ValueError(msg)
        listed = {q.id for q in self.quantities}
        for deliverable in self.deliverables:
            unlisted = [q for q in deliverable.quantities if q not in listed]
            if unlisted:
                msg = (
                    f"deliverable '{deliverable.id}' names quantities the topic "
                    f"does not list: {', '.join(unlisted)}"
                )
                raise ValueError(msg)
        return self


class TopicSection(_Card):
    """A topic as it applies to one model: the frontmatter of a model card."""

    methods: list[MethodRef] = []
    defaults: list[dict[str, Any]] = []
    plots: list[PlotRef] = []
    questions: list[Question] = []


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


class ReferenceTaxonomy(_Card):
    """The external framework a demand carrier's sector split follows."""

    framework: str
    concepts: list[str] = []
    sources: list[str] = []


class CarrierAssert(_Card):
    """A check on a prepared or solved network that the carrier landed."""

    name: str
    variant: str = ""
    check: str
    stage: str = ""
    note: str = ""


class CarrierFrontmatter(_Card):
    """The YAML header of a general carrier card, whose book is its directory."""

    id: str
    title: str
    summary: str
    when_to_use: list[str]
    reference_taxonomy: ReferenceTaxonomy | None = None


class CarrierSection(_Card):
    """A carrier as it applies to one model: the frontmatter of a model card."""

    out_of_box: OutOfBox = OutOfBox()
    levers: list[Lever] = []
    boundary: list[BoundaryRung] = []
    where: list[dict[str, Any]] = []
    data_dependencies: list[Any] = []
    demand_dimensions: dict[str, Any] | None = None
    asserts: list[CarrierAssert] = []


class MethodFrontmatter(_Card):
    """The YAML header of a general method card."""

    id: str
    title: str
    family: str = ""
    when_to_use: list[str]


class MethodSection(_Card):
    """A method as it applies to one model: the frontmatter of a model card."""

    execution: list[Any] = []
    invalidates: list[str] = []
    budget: dict[str, Any] = {}
    success_metric: list[dict[str, Any]] = []


class Topic(TopicFrontmatter):
    """A study question and, when the model covers it, how the model answers."""

    kind: ClassVar[str] = "topics"
    sections: ClassVar[tuple[str, ...]] = TOPIC_SECTIONS
    section_type: ClassVar[type[_Card]] = TopicSection

    concept: str | None
    section: TopicSection | None
    prose: dict[str, str]
    covered: bool
    text: str
    general_text: str
    model_text: str | None


class Carrier(CarrierFrontmatter):
    """A technology or demand the model can carry, with its levers and ladder."""

    kind: ClassVar[str] = "carriers"
    sections: ClassVar[tuple[str, ...]] = CARRIER_SECTIONS
    section_type: ClassVar[type[_Card]] = CarrierSection

    book: CarrierBook
    concept: str | None
    section: CarrierSection | None
    prose: dict[str, str]
    covered: bool
    text: str
    general_text: str
    model_text: str | None


class Method(MethodFrontmatter):
    """An analysis the assistant can run on a network."""

    kind: ClassVar[str] = "methods"
    sections: ClassVar[tuple[str, ...]] = METHOD_SECTIONS
    section_type: ClassVar[type[_Card]] = MethodSection

    concept: str | None
    section: MethodSection | None
    prose: dict[str, str]
    covered: bool
    text: str
    general_text: str
    model_text: str | None


class InputFile(_Card):
    """A project file worth drawing, and the query that draws it."""

    path: str
    source: Literal["grid", "geometry", "table"]
    shows: str
    question: str
    query: dict[str, Any]


class InputFigures(_Card):
    """The input files a model's runs carry, with the figure each one answers."""

    id: str
    title: str
    files: list[InputFile]


class DataQuality(_Lenient):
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
    """The registry tree under `root`, read for one `model` pinned at `pin`.

    Only `Registry.knowledge` builds one. Without a model the handle is general
    only: every card is uncovered, and there is no pin, context or gold of a model.
    """

    root: Path
    model: str | None = None
    pin: str | None = None

    def topics(self) -> list[Topic]:
        """Every general topic composed, sorted by id."""
        return sorted(
            (self._compose(Topic, path) for path in self._glob("topics")),
            key=lambda topic: topic.id,
        )

    @overload
    def topic(
        self, slug: str, *, strict: Literal[True] = True
    ) -> tuple[Topic, TopicSection]: ...
    @overload
    def topic(
        self, slug: str, *, strict: bool
    ) -> tuple[Topic, TopicSection | None]: ...
    def topic(
        self, slug: str, *, strict: bool = True
    ) -> tuple[Topic, TopicSection | None]:
        """One topic card and the model's section of it.

        With `strict=False` an uncovered card returns a `None` section instead
        of raising, an unknown id still raises.
        """
        base = self.root / "general" / "topics"
        path = _first(base, base / f"{slug}.md")
        if path is None:
            msg = f"No topic '{slug}'; call list_topics"
            raise KnowledgeError(msg)
        topic = self._compose(Topic, path)
        return topic, self._section(topic, topic.section, strict=strict)

    def carriers(self) -> list[Carrier]:
        """Every general carrier composed, sorted by (book, id)."""
        return sorted(
            (self._compose(Carrier, path) for path in self._glob("carriers", "*/")),
            key=lambda carrier: (carrier.book, carrier.id),
        )

    @overload
    def carrier(
        self,
        slug: str,
        book: CarrierBook | None = None,
        *,
        strict: Literal[True] = True,
    ) -> tuple[Carrier, CarrierSection]: ...
    @overload
    def carrier(
        self, slug: str, book: CarrierBook | None = None, *, strict: bool
    ) -> tuple[Carrier, CarrierSection | None]: ...
    def carrier(
        self, slug: str, book: CarrierBook | None = None, *, strict: bool = True
    ) -> tuple[Carrier, CarrierSection | None]:
        """One carrier card and the model's section, searching all books if no book.

        `strict=False` returns a `None` section for an uncovered card.
        """
        base = self.root / "general" / "carriers"
        books = (
            CARRIER_BOOKS
            if book is None
            else tuple(b for b in CARRIER_BOOKS if b == book)
        )
        for candidate in books:
            path = _first(base, base / candidate / f"{slug}.md")
            if path is not None:
                carrier = self._compose(Carrier, path)
                return carrier, self._section(carrier, carrier.section, strict=strict)
        where = f" in {book}" if book is not None else ""
        msg = f"No carrier '{slug}'{where}; call list_carriers"
        raise KnowledgeError(msg)

    def methods(self) -> list[Method]:
        """Every general method composed, sorted by id."""
        return sorted(
            (self._compose(Method, path) for path in self._glob("methods")),
            key=lambda method: method.id,
        )

    @overload
    def method(
        self, slug: str, *, strict: Literal[True] = True
    ) -> tuple[Method, MethodSection]: ...
    @overload
    def method(
        self, slug: str, *, strict: bool
    ) -> tuple[Method, MethodSection | None]: ...
    def method(
        self, slug: str, *, strict: bool = True
    ) -> tuple[Method, MethodSection | None]:
        """One method spec and the model's section, `None` if uncovered, not strict."""
        base = self.root / "general" / "methods"
        path = _first(base, base / f"{slug}.md")
        if path is None:
            msg = (
                f"No method '{slug}'; call get_topic_card for the methods a topic names"
            )
            raise KnowledgeError(msg)
        method = self._compose(Method, path)
        return method, self._section(method, method.section, strict=strict)

    def input_cards(self) -> list[InputFigures]:
        """Every inputs card of the model, sorted by id."""
        base = self._model_dir("inputs")
        if base is None:
            return []
        cards = [
            _parse(
                InputFigures, _read(path, "inputs", path.stem), f"inputs/{path.stem}"
            )
            for path in base.glob("*.yaml")
        ]
        return sorted(cards, key=lambda card: card.id)

    def input_files(self) -> list[InputFile]:
        """The model's input files over every inputs card, sorted by card id."""
        return [file for card in self.input_cards() for file in card.files]

    def data_quality_cards(self) -> list[DataQuality]:
        """Every country scorecard for the model, sorted by file name."""
        countries = self._model_dir("data_quality", "countries")
        if countries is None:
            return []
        return [
            _parse(
                DataQuality,
                _read(path, "data_quality", path.stem),
                f"data_quality/{path.stem}",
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
        countries = self._model_dir("data_quality", "countries")
        path = (
            None if countries is None else _first(countries, countries / f"{code}.yaml")
        )
        if path is None:
            msg = f"No data quality card for {code} in {self.model or 'no model'}"
            raise KnowledgeError(msg)
        return _parse(
            DataQuality,
            _read(path, "data_quality", code),
            f"data_quality/{code}",
        )

    def configs(self) -> "list[ConfigEntry]":
        """Every config entry of the model as written, sorted by id."""
        from knowledge.runs import ConfigEntry  # noqa: PLC0415

        return [
            self._entry(ConfigEntry, "configs", path)
            for path in self._entries("configs")
        ]

    def config(self, slug: str) -> "ConfigEntry":
        """One config, a variation with the fields it leaves None from its root."""
        from knowledge.runs import ConfigEntry  # noqa: PLC0415

        entry = self._entry(ConfigEntry, "configs", self._entry_path("configs", slug))
        if entry.based_on is None:
            return entry
        parent = self._entry(
            ConfigEntry, "configs", self._entry_path("configs", entry.based_on)
        )
        if parent.based_on is not None:
            msg = (
                f"The config '{slug}' is based on '{entry.based_on}', which is "
                "itself a variation; base it on a root config"
            )
            raise KnowledgeError(msg)
        return entry.resolved(parent)

    def runs(self) -> "list[RunEntry]":
        """Every run entry of the model, sorted by name."""
        from knowledge.runs import RunEntry  # noqa: PLC0415

        return [self._entry(RunEntry, "runs", path) for path in self._entries("runs")]

    def run(self, name: str) -> "RunEntry":
        """One run entry by its name, the folder under the checkout's `results/`."""
        from knowledge.runs import RunEntry  # noqa: PLC0415

        return self._entry(RunEntry, "runs", self._entry_path("runs", name))

    def quantities(self) -> "list[Quantity]":
        """The general quantity vocabulary, in file order; empty without a file."""
        from knowledge.quantities import QuantityFile  # noqa: PLC0415

        path = self.root / "general" / "quantities.yaml"
        if not path.is_file():
            return []
        doc = _read(path, "general", "quantities")
        return _parse(QuantityFile, doc, "general/quantities").quantities

    def recipes(self) -> "list[Recipe]":
        """The model's recipes, each for a quantity of the vocabulary."""
        found = self._recipe_file()
        if found is None:
            return []
        known = {q.id for q in self.quantities()}
        for recipe in found.recipes:
            if recipe.id not in known:
                msg = (
                    f"The knowledge card 'models/{self.model}/quantities' has a recipe "
                    f"for '{recipe.id}', which general/quantities.yaml does not define"
                )
                raise KnowledgeError(msg)
        return found.recipes

    def quantity(self, slug: str) -> "tuple[Quantity, Recipe | None]":
        """One quantity and the bound model's recipe for it, `None` without one."""
        quantity = next((q for q in self.quantities() if q.id == slug), None)
        if quantity is None:
            ids = ", ".join(q.id for q in self.quantities())
            msg = f"No quantity '{slug}' in general/quantities.yaml, which has {ids}"
            raise KnowledgeError(msg)
        recipe = next((r for r in self.recipes() if r.id == slug), None)
        return quantity, recipe

    def driver(self) -> str:
        """The model's program that runs recipes over solved files."""
        found = self._recipe_file()
        if found is None:
            msg = f"{self.model or 'No model'} has no quantity recipes"
            raise KnowledgeError(msg)
        return found.driver

    def _recipe_file(self) -> "RecipeFile | None":
        from knowledge.quantities import RecipeFile  # noqa: PLC0415

        base = self._model_dir()
        path = None if base is None else base / "quantities.yaml"
        if path is None or not path.is_file():
            return None
        label = f"models/{self.model}/quantities"
        return _parse(
            RecipeFile, _read(path, "models", f"{self.model}/quantities"), label
        )

    def _entries(self, kind: str) -> list[Path]:
        base = self._model_dir(kind)
        return [] if base is None else sorted(base.glob("*.yaml"))

    def _entry_path(self, kind: str, slug: str) -> Path:
        base = self._model_dir(kind)
        path = None if base is None else _first(base, base / f"{slug}.yaml")
        if path is None:
            noun = kind.removesuffix("s")
            msg = f"No {noun} '{slug}' in {self.model or 'no model'}"
            raise KnowledgeError(msg)
        return path

    def _entry[E: _Card](self, cls: type[E], kind: str, path: Path) -> E:
        label = f"{kind}/{path.stem}"
        entry = _parse(cls, _read(path, kind, path.stem), label)
        if entry.id != path.stem:  # type: ignore[attr-defined]
            msg = (
                f"The knowledge card '{label}' has id "
                f"'{entry.id}', not '{path.stem}'"  # type: ignore[attr-defined]
            )
            raise KnowledgeError(msg)
        return entry

    def gold_cases(self) -> "list[GoldCase]":
        """The gold cases of the model and of `general/gold`, sorted by id."""
        from knowledge.gold import read_cases  # noqa: PLC0415

        return [case for _, case in read_cases(self.root, self.model)]

    def context(self) -> list[str]:
        """The texts of the model's `context/*.md`, in file-name order."""
        base = self._model_dir("context")
        if base is None:
            return []
        return [path.read_text(encoding="utf-8") for path in sorted(base.glob("*.md"))]

    def _model_dir(self, *parts: str) -> Path | None:
        if self.model is None:
            return None
        return self.root.joinpath("models", self.model, *parts)

    def _glob(self, kind: str, nested: str = "") -> list[Path]:
        return sorted((self.root / "general" / kind).glob(f"{nested}*.md"))

    @overload
    def _section[S: _Card](
        self,
        card: Topic | Carrier | Method,
        section: S | None,
        *,
        strict: Literal[True],
    ) -> S: ...
    @overload
    def _section[S: _Card](
        self, card: Topic | Carrier | Method, section: S | None, *, strict: bool
    ) -> S | None: ...
    def _section[S: _Card](
        self, card: Topic | Carrier | Method, section: S | None, *, strict: bool
    ) -> S | None:
        """`section` of `card`, or the error that stops the carry-over."""
        if section is not None or not strict:
            return section
        who = self.model or "model"
        if self.model is None:
            covers = "no model is selected"
        else:
            covered = ", ".join(self._covered_by(card)) or "no models"
            covers = f"it covers: {covered}"
        msg = (
            f"{card.kind}/{card.id} has no {who} section, {covers}. "
            f"Do not carry it over to {who}."
        )
        raise KnowledgeError(msg)

    def _covered_by(self, card: Any) -> list[str]:
        rel = _rel(card)
        return sorted(
            path.parent.name
            for path in (self.root / "models").glob("*/model.yaml")
            if (path.parent / rel).is_file()
        )

    def _compose[C: Topic | Carrier | Method](self, cls: type[C], path: Path) -> C:
        """A general card with the model's twin of it, when there is one."""
        general = self.root / "general" / cls.kind
        rel = path.relative_to(general)
        extra: dict[str, Any] = {}
        if cls is Carrier:
            extra["book"] = path.parent.name
        label = f"{cls.kind}/{path.stem}"
        text = _text(path, label)
        head, lines = _split(text, label)
        frontmatter: type[_Card] = cls.__bases__[0]
        general_fields = _parse(frontmatter, head, label)
        if general_fields.id != path.stem:  # type: ignore[attr-defined]
            msg = (
                f"The knowledge card '{label}' has id "
                f"'{general_fields.id}', not '{path.stem}'"  # type: ignore[attr-defined]
            )
            raise KnowledgeError(msg)
        concept = _concept(lines, label)
        twin = self._model_dir(cls.kind, str(rel))
        section: _Card | None = None
        prose: dict[str, str] = {}
        general_text = text
        model_text: str | None = None
        if twin is not None and twin.is_file():
            model_label = f"models/{self.model}/{cls.kind}/{rel.as_posix()}"
            model_text = _text(twin, model_label)
            section, prose = _model_card(cls, model_text, model_label)
            text = _join(text, model_text)
        return _parse(
            cls,
            {
                **general_fields.model_dump(),
                **extra,
                "concept": concept,
                "section": section,
                "prose": prose,
                "covered": section is not None,
                "text": text,
                "general_text": general_text,
                "model_text": model_text,
            },
            label,
        )


def _rel(card: Any) -> Path:
    """The path of a card under a tree's `general/` or `models/<id>/`."""
    if card.kind == "carriers":
        return Path("carriers", card.book, f"{card.id}.md")
    return Path(card.kind, f"{card.id}.md")


def orphan_cards(root: Path, model: str) -> list[str]:
    """The model's cards with no general twin, as paths under `root`."""
    base = root / "models" / model
    return [
        path.relative_to(root).as_posix()
        for kind in (Topic.kind, Carrier.kind, Method.kind)
        for path in sorted((base / kind).rglob("*.md"))
        if not (root / "general" / path.relative_to(base)).is_file()
    ]


def _join(general: str, model: str) -> str:
    """The general text, a blank line, then the model text, both verbatim."""
    gap = "\n" if general.endswith("\n") else "\n\n"
    return f"{general}{gap}{model}"


def _model_card[C: Topic | Carrier | Method](
    cls: type[C], text: str, label: str
) -> tuple[_Card, dict[str, str]]:
    """A model card's section and its prose by heading."""
    head, lines = _split(text, label, frontmatter=False)
    section = _parse(cls.section_type, head, label)
    parsed = _sections(lines, label)
    _check_sections(label, [h for h, _ in parsed], cls.sections)
    return section, {h: "\n".join(body).strip() for h, body in parsed}


def _concept(lines: list[str], label: str) -> str | None:
    """The text of the one `## Concept` section, None for an empty body."""
    parsed = _sections(lines, label)
    if not parsed:
        return None
    names = [h for h, _ in parsed]
    if names != [CONCEPT]:
        msg = (
            f"The knowledge card '{label}' needs an empty body or one "
            f"'## {CONCEPT}' section, and has {', '.join(names)}"
        )
        raise KnowledgeError(msg)
    text = "\n".join(parsed[0][1]).strip()
    if not text:
        msg = f"The knowledge card '{label}' has an empty '## {CONCEPT}' section"
        raise KnowledgeError(msg)
    return text


def default_root() -> Path:
    """The registry root shipped with the package."""
    return Path(str(resources.files("knowledge") / "base"))


_MIN_ANCHOR_CITE = 7


def anchor_matches(ref: str, cited: str) -> bool:
    """Whether a cited commit names the anchor `ref`: a prefix either way, 7+ chars."""
    return len(cited) >= _MIN_ANCHOR_CITE and (
        ref.startswith(cited) or cited.startswith(ref)
    )


def _text(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"The knowledge card '{label}' is malformed and cannot be read"
        raise KnowledgeError(msg) from exc


def _split(
    text: str, label: str, *, frontmatter: bool = True
) -> tuple[dict[str, Any], list[str]]:
    """The frontmatter mapping and the lines after it.

    A model card may have no frontmatter at all, which reads as an empty one.
    """
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != _FRONTMATTER_FENCE:
        if not frontmatter:
            return {}, lines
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
    if head is None:
        head = {}
    if not isinstance(head, dict):
        msg = f"The knowledge card '{label}' is malformed"
        raise KnowledgeError(msg)
    return head, lines[end + 1 :]


def _sections(lines: list[str], label: str) -> list[tuple[str, list[str]]]:
    """[(heading, lines)] of the `##` sections, ignoring headings in fences."""
    parsed: list[tuple[str, list[str]]] = []
    fenced = False
    for line in lines:
        if line.lstrip().startswith(_FENCES):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            parsed.append((line[3:].strip(), []))
            continue
        if parsed:
            parsed[-1][1].append(line)
        elif line.strip():
            msg = f"The knowledge card '{label}' has text outside a section"
            raise KnowledgeError(msg)
    return parsed


def _check_sections(label: str, got: list[str], required: tuple[str, ...]) -> None:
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
        f"The knowledge card '{label}' {what}; "
        f"it needs exactly {want}, in that order, and has {', '.join(got) or 'none'}"
    )
    raise KnowledgeError(msg)


def _parse[C: BaseModel](cls: type[C], doc: dict[str, Any], label: str) -> C:
    """A card as its model, or an error naming the card and the bad fields."""
    try:
        return cls.model_validate(doc)
    except ValidationError as exc:
        msg = f"The knowledge card '{label}' is invalid at {_locs(exc)}"
        raise KnowledgeError(msg) from exc


def _locs(exc: ValidationError) -> str:
    """The distinct field paths a validation error names, with a rule's own text."""

    def where(error: Any) -> str:
        loc = ".".join(str(part) for part in error["loc"])
        if error["type"] != "value_error":
            return loc
        rule = str(error["msg"]).removeprefix("Value error, ")
        return f"{loc}: {rule}" if loc else rule

    return ", ".join(dict.fromkeys(where(e) for e in exc.errors()))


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
