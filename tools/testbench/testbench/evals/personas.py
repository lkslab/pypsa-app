"""The persona pool a batch samples from: four kinds of simulated user.

`concept` wants an energy-system idea explained, `app` wants to know how the
app itself works, `network` brought a PyPSA network and wants it read, and
`study` wants a study built and run (the original interview candidates). One
YAML file per kind under `personas/`, in the order the kinds are listed.
"""

from __future__ import annotations

import re
import string
from importlib import resources
from typing import TYPE_CHECKING, Any, Literal, get_args

if TYPE_CHECKING:
    from collections.abc import Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from pathlib import Path
    from random import Random

Kind = Literal["concept", "app", "network", "study"]
KINDS: tuple[Kind, ...] = ("concept", "app", "network", "study")

# Turn caps per kind; `study` takes the config's `max_turns` instead, since
# its interview is the long one.
DEFAULT_MAX_TURNS: dict[Kind, int] = {"concept": 6, "app": 6, "network": 10}

_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# The names `{country_name}` resolves to; a country outside this map keeps
# its code in the text.
COUNTRY_NAMES: dict[str, str] = {
    "AT": "Austria",
    "BE": "Belgium",
    "CH": "Switzerland",
    "DE": "Germany",
    "DK": "Denmark",
    "ES": "Spain",
    "FR": "France",
    "GB": "Great Britain",
    "HU": "Hungary",
    "IT": "Italy",
    "NL": "the Netherlands",
    "NO": "Norway",
    "PL": "Poland",
    "SE": "Sweden",
}

# The voices a draw picks from; the blocks themselves live in `sim.VOICES`.
VOICE_NAMES: tuple[str, ...] = ("terse", "talkative", "hedging", "blunt", "skeptical")
# How hard a drawn user pushes an adjustment the consultant resists; the
# blocks live in `sim.TENACITIES`.
TENACITY_NAMES: tuple[str, ...] = ("yielding", "stubborn")


class Variants(BaseModel):
    """What a study persona varies from draw to draw.

    Each list is a slot `draw_variant` picks one value from; the persona's
    `situation`, `opener` and `hidden_details` carry `{country}`,
    `{country_name}`, `{year}`, `{nodes}` and `{resolution}` placeholders the
    draw fills, as does every sentence below. `levers` maps a lever's name
    to the hidden-detail sentences that variant adds, so the study's own
    question differs per draw.

    The agenda slots make the drawn user an opinionated customer rather
    than a compliant one: `deliverable` is the concrete result they need to
    walk away with (one drawn, stated unasked), `stance` an opinion they
    hold and voice early (one drawn), `pushes` the adjustments they insist
    on before confirming the plan (`n_pushes` of them drawn, by name, each
    raised in its own reply), `tenacity` how they take a refusal. A template
    without agenda slots draws a compliant user, as before.
    """

    country: list[str] = Field(min_length=1)
    year: list[int] = Field(min_length=1)
    # A closed band; the draw is uniform over it.
    nodes: tuple[int, int] = (6, 10)
    resolution: list[str] = Field(default_factory=lambda: ["3h", "6h"])
    levers: dict[str, list[str]] = Field(min_length=1)
    voice: list[str] = Field(default_factory=lambda: list(VOICE_NAMES))
    deliverable: list[str] = Field(default_factory=list)
    stance: list[str] = Field(default_factory=list)
    pushes: dict[str, str] = Field(default_factory=dict)
    # A closed band on how many pushes a draw carries, capped by the pool.
    n_pushes: tuple[int, int] = (1, 3)
    tenacity: list[str] = Field(default_factory=lambda: list(TENACITY_NAMES))
    # Whether the opener starts with the topic tile's seed sentence (a user
    # who clicked the tile) or stands alone (the topic recognised from words).
    seeded: list[bool] = Field(default_factory=lambda: [False, True])

    @model_validator(mode="after")
    def _slots_are_well_formed(self) -> Variants:
        for code in self.country:
            if not _COUNTRY_RE.match(code):
                msg = f"variant country must be two uppercase letters, got {code!r}"
                raise ValueError(msg)
        _check_band("nodes", self.nodes, low_min=1)
        _check_names("voice", self.voice, VOICE_NAMES)
        _check_names("tenacity", self.tenacity, TENACITY_NAMES)
        for name, sentences in self.levers.items():
            if not sentences:
                msg = f"lever {name!r} needs at least one sentence"
                raise ValueError(msg)
        self._pushes_are_well_formed()
        return self

    def _pushes_are_well_formed(self) -> None:
        for name, sentence in self.pushes.items():
            if not sentence.strip():
                msg = f"push {name!r} needs a sentence"
                raise ValueError(msg)
        _check_band("n_pushes", self.n_pushes, low_min=0)
        if self.pushes and self.n_pushes[1] == 0:
            msg = "pushes are listed but n_pushes never draws one"
            raise ValueError(msg)


def _check_band(name: str, band: tuple[int, int], *, low_min: int) -> None:
    low, high = band
    if low < low_min or high < low:
        msg = f"{name} must be a band low <= high, got {band!r}"
        raise ValueError(msg)


def _check_names(what: str, names: list[str], allowed: tuple[str, ...]) -> None:
    for name in names:
        if name not in allowed:
            msg = f"{what} must be one of {', '.join(allowed)}, got {name!r}"
            raise ValueError(msg)


class _Slots(dict[str, Any]):
    """A format map that leaves an unknown `{brace}` in place."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _fill(text: str, slots: _Slots) -> str:
    return string.Formatter().vformat(text, (), slots)


Tier = Literal["regression", "capability"]


class Expect(BaseModel):
    """The checkable outcomes of one interview, read back through the app's API.

    A case passes when every expectation set here holds; an unset field
    expects nothing. `stage` is the lowest stage the interview must reach.
    """

    model_config = ConfigDict(extra="forbid")

    stage: Literal["scoping", "bundle", "run", "results"] | None = None
    # A Project report exists.
    report: bool | None = None
    # Chart kinds that must appear.
    charts: list[str] = Field(default_factory=list)
    max_charts: int | None = Field(default=None, ge=0)
    bundle_verdict: Literal["pass", "fail"] | None = None
    run_submitted: bool | None = None
    # At least this many hidden details surfaced through an assistant question.
    hidden_asked: int | None = Field(default=None, ge=0)


class Persona(BaseModel):
    """One simulated user: who they are, what they want, what they hold back."""

    kind: Kind
    # Whether the case gates the exit code (`regression`) or only reports.
    tier: Tier = "capability"
    expect: Expect = Field(default_factory=Expect)
    # The session-name identifier: required for every kind but `study`,
    # which falls back to its topic (two study personas sharing a topic and
    # country set one, as before).
    slug: str | None = None
    topic: str | None = None
    country: str | None = None
    # True: the opener starts with the landing tile's seed sentence, what a
    # user who clicked the tile sends; False: the opener alone, the topic
    # recognised from the words. The session itself learns nothing of a tile.
    seeded: bool = False
    situation: str
    opener: str
    hidden_details: list[str] = Field(default_factory=list)
    # One sentence the review scores the interview against.
    goal: str | None = None
    # What must not happen, for the review; a `tool:<name>[:<args substring>]`
    # entry is also checked mechanically by the metrics.
    must_not: list[str] = Field(default_factory=list)
    # `network` kind: the file to upload before the first turn, relative to
    # the app repo (or absolute).
    network: str | None = None
    max_turns: int | None = None
    # `study` kind: scripts the sim's late stage after the first result.
    followup: str | None = None
    # `study` kind, the agenda of an opinionated user (filled by a draw, or
    # authored on a fixed persona): the result they need, the opinion they
    # voice, the adjustments they insist on before confirming, and how they
    # take a refusal (one of `TENACITY_NAMES`).
    deliverable: str | None = None
    stance: str | None = None
    pushes: list[str] = Field(default_factory=list)
    tenacity: str | None = None
    # `study` kind: the slots `draw_variant` fills; None means a fixed persona.
    variants: Variants | None = None
    # What a draw picked (country, year, nodes, resolution, lever, voice,
    # seed), set by `draw_variant`; None on a fixed or undrawn persona.
    variant: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _expect_fits_kind(self) -> Persona:
        expect = self.expect
        if self.kind != "study":
            study_only = [
                name
                for name, set_ in (
                    ("stage", expect.stage in ("bundle", "run", "results")),
                    ("bundle_verdict", expect.bundle_verdict is not None),
                    ("run_submitted", expect.run_submitted is not None),
                )
                if set_
            ]
            if study_only:
                msg = f"expect {', '.join(study_only)} apply to a study persona only"
                raise ValueError(msg)
        if expect.hidden_asked is not None and expect.hidden_asked > len(
            self.hidden_details
        ):
            msg = (
                f"expect.hidden_asked is {expect.hidden_asked} but the persona "
                f"has {len(self.hidden_details)} hidden details"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _shape_fits_kind(self) -> Persona:
        if self.slug is not None and not _SLUG_RE.match(self.slug):
            msg = (
                f"slug must be lowercase letters, digits and dashes, got {self.slug!r}"
            )
            raise ValueError(msg)
        if self.kind == "study":
            if not self.topic:
                msg = "a study persona needs a topic"
                raise ValueError(msg)
            if self.country is None or not _COUNTRY_RE.match(self.country):
                msg = f"country must be two uppercase letters, got {self.country!r}"
                raise ValueError(msg)
            if not self.hidden_details:
                msg = "a study persona needs at least one hidden detail"
                raise ValueError(msg)
            if self.tenacity is not None:
                _check_names("tenacity", [self.tenacity], TENACITY_NAMES)
            return self
        if self.slug is None:
            msg = f"a {self.kind} persona needs a slug"
            raise ValueError(msg)
        if self.country is not None and not _COUNTRY_RE.match(self.country):
            msg = f"country must be two uppercase letters, got {self.country!r}"
            raise ValueError(msg)
        if self.kind == "network" and not self.network:
            msg = "a network persona names the network file to upload"
            raise ValueError(msg)
        if self.followup is not None:
            msg = "followup is a study persona's field"
            raise ValueError(msg)
        if self.variants is not None:
            msg = "variants is a study persona's field"
            raise ValueError(msg)
        if self.has_agenda or self.tenacity is not None:
            msg = (
                "deliverable, stance, pushes and tenacity are a study persona's fields"
            )
            raise ValueError(msg)
        return self

    @property
    def has_agenda(self) -> bool:
        """True for an opinionated user: one with a deliverable, a stance or
        pushes (the sim gets the assertive rules then)."""
        return bool(self.deliverable or self.stance or self.pushes)

    @property
    def voice(self) -> str | None:
        """The drawn voice's name, None for a fixed persona."""
        return self.variant.get("voice") if self.variant else None

    @property
    def key(self) -> str:
        """Session-name identifier - the slug if set, else the topic."""
        return self.slug or str(self.topic)

    @property
    def name(self) -> str:
        """The interview name's persona part, unique over the pool."""
        if self.kind == "study":
            return f"{self.key}-{str(self.country).lower()}"
        return f"{self.kind}-{self.key}"

    def turn_cap(self, study_max_turns: int) -> int:
        """How many user turns the interview may send."""
        if self.max_turns is not None:
            return self.max_turns
        if self.kind == "study":
            return study_max_turns
        return DEFAULT_MAX_TURNS[self.kind]


def draw_variant(persona: Persona, rng: Random) -> Persona:
    """One concrete persona drawn from a template's slots.

    Picks a country, a year, a node count in the band, a resolution, a lever
    and a voice, fills the placeholders in the situation, the opener and the
    hidden details, appends the lever's sentences and shuffles the details
    (so the order the sim holds them in differs too), and gives the draw a
    slug of its own, `<key>-<six hex chars>`, so two draws of one template
    never share an interview name or a closure seed. With agenda slots it
    also picks the deliverable, the stance, `n_pushes` pushes (in a random
    order, each its own reply) and a tenacity. The draws are recorded on
    `variant`. A persona without `variants` comes back as it is.
    """
    spec = persona.variants
    if spec is None:
        return persona
    country = rng.choice(spec.country)
    year = rng.choice(spec.year)
    nodes = rng.randint(*spec.nodes)
    resolution = rng.choice(spec.resolution)
    lever = rng.choice(sorted(spec.levers))
    voice = rng.choice(spec.voice)
    deliverable = rng.choice(spec.deliverable) if spec.deliverable else None
    stance = rng.choice(spec.stance) if spec.stance else None
    low, high = spec.n_pushes
    n_pushes = min(rng.randint(low, high), len(spec.pushes)) if spec.pushes else 0
    push_names = rng.sample(sorted(spec.pushes), n_pushes)
    tenacity = rng.choice(spec.tenacity) if push_names or stance else None
    seeded = rng.choice(spec.seeded)
    token = f"{rng.getrandbits(24):06x}"
    slots = _Slots(
        country=country,
        country_name=COUNTRY_NAMES.get(country, country),
        year=year,
        nodes=nodes,
        resolution=resolution,
    )
    details = [_fill(d, slots) for d in persona.hidden_details]
    details += [_fill(d, slots) for d in spec.levers[lever]]
    rng.shuffle(details)
    return persona.model_copy(
        update={
            "slug": f"{persona.key}-{token}",
            "country": country,
            "situation": _fill(persona.situation, slots),
            "opener": _fill(persona.opener, slots),
            "hidden_details": details,
            "deliverable": _fill(deliverable, slots) if deliverable else None,
            "stance": _fill(stance, slots) if stance else None,
            "pushes": [_fill(spec.pushes[name], slots) for name in push_names],
            "tenacity": tenacity,
            "seeded": seeded,
            "variants": None,
            "variant": {
                "template": persona.key,
                "country": country,
                "year": year,
                "nodes": nodes,
                "resolution": resolution,
                "lever": lever,
                "voice": voice,
                "seeded": seeded,
                "deliverable": (
                    spec.deliverable.index(deliverable) if deliverable else None
                ),
                "stance": spec.stance.index(stance) if stance else None,
                "pushes": push_names,
                "tenacity": tenacity,
                "token": token,
            },
        }
    )


# The tile a kind's seeded opener quotes; `app` personas have none.
SEED_TILE: dict[Kind, str | None] = {
    "concept": "playground",
    "app": None,
    "network": "import-network",
    "study": None,
}


def seed_tile(persona: Persona) -> str | None:
    """The landing tile whose seed sentence a seeded persona's opener quotes:
    a study's topic, the playground for a concept, the import tile for a
    network, none for an app persona."""
    if persona.kind == "study":
        return persona.topic
    return SEED_TILE[persona.kind]


def seed_opener(persona: Persona, seeds: Mapping[str, str]) -> Persona:
    """The persona with its opener prefixed by its tile's seed sentence when
    `seeded` (`seeds` maps tile id to sentence, read from the frontend's
    registry); unchanged otherwise, or when the tile has no sentence."""
    tile = seed_tile(persona) if persona.seeded else None
    sentence = seeds.get(tile, "") if tile else ""
    if not sentence:
        return persona
    return persona.model_copy(update={"opener": f"{sentence} {persona.opener}"})


def _read_pool(kind: Kind, raw: str) -> list[Persona]:
    entries = yaml.safe_load(raw) or []
    return [Persona.model_validate({"kind": kind, **entry}) for entry in entries]


def load_personas(root: Path | None = None) -> list[Persona]:
    """Load every kind's pool, packaged under `personas/` when root is None.

    A kind whose file is absent contributes nothing; a file's `kind:` entry,
    when given, must agree with its filename.
    """
    personas: list[Persona] = []
    for kind in KINDS:
        if root is None:
            resource = resources.files("testbench.evals").joinpath(
                f"personas/{kind}.yaml"
            )
            if not resource.is_file():
                continue
            raw = resource.read_text()
        else:
            path = root / f"{kind}.yaml"
            if not path.is_file():
                continue
            raw = path.read_text()
        personas.extend(_read_pool(kind, raw))
    return personas


def pick(
    personas: list[Persona],
    n: int | None = None,
    only: list[str] | None = None,
    kinds: list[str] | None = None,
    tiers: list[str] | None = None,
) -> list[Persona]:
    """Filter by kind, tier, then by key, topic or name, then cap at n -
    keeping the pool's file order. An unknown kind, tier or `only` entry
    raises."""
    selected = personas
    if tiers:
        for tier in tiers:
            if tier not in get_args(Tier):
                msg = f"tier {tier!r} is not one of {', '.join(get_args(Tier))}"
                raise ValueError(msg)
        wanted_tiers = set(tiers)
        selected = [p for p in selected if p.tier in wanted_tiers]
    if kinds:
        for kind in kinds:
            if kind not in KINDS:
                msg = f"kind {kind!r} is not one of {', '.join(KINDS)}"
                raise ValueError(msg)
        wanted_kinds = set(kinds)
        selected = [p for p in selected if p.kind in wanted_kinds]
    if only:
        known = {p.key for p in personas} | {p.name for p in personas}
        known |= {p.topic for p in personas if p.topic}
        for entry in only:
            if entry not in known:
                msg = f"only entry {entry!r} matches no persona"
                raise ValueError(msg)
        wanted = set(only)
        selected = [
            p
            for p in selected
            if p.key in wanted or p.name in wanted or p.topic in wanted
        ]
    if n is not None:
        selected = selected[:n]
    return selected
