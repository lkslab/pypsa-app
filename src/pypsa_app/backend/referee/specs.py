"""The specs contract: settled study framing as typed keys, value plus a one-line why.

`KEYS` is the key vocabulary, `specs_scaffold` renders a fresh session's skeleton, and
`check_specs` is the pure oracle (session dir plus stage in, `Verdict` out).
"""

import re
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.referee.verdict import Stage, Verdict
from pypsa_app.backend.workflows.profile import PROFILES, WorkflowProfile

_SCHEMA_VERSION = "1"
_WHY_MAX_WORDS = 20
_STAGE_ORDER: tuple[Stage, ...] = ("scoping", "pre-bundle", "post-oracle")
_SCAFFOLD_NOTE = (
    "settled study framing only. Write a key the moment it is settled, by "
    "the user or by their words, the landing tile or the geography, value "
    "plus a one-line why, said in the chat, and never before. Open "
    "questions live in the conversation, not here."
)

# A list-typed frame key set to this keeps the model default, the bundle sets nothing.
ALL = "all"

_ISO2_RE = r"^[A-Z]{2}$"
# A scenario case name, slugged because it names the run and the bundle entry.
SCENARIO_SLUG_RE = r"^[a-z0-9][a-z0-9-]{0,39}$"


# pypsa-eur's `sector.<toggle>` switches. Power only is spelled ["electricity"].
SECTORS: tuple[str, ...] = (
    "transport",
    "heating",
    "biomass",
    "industry",
    "shipping",
    "aviation",
    "agriculture",
    "fossil_fuels",
)
ELECTRICITY_ONLY = "electricity"

# An emissions target is pypsa-eur's co2_budget.upper, a fraction of 1990 emissions
# per planning year; a carbon price is costs.emission_prices.co2, EUR/tCO2 per
# planning year. Both key on the same year range.
_CO2_YEAR_MIN, _CO2_YEAR_MAX = 1990, 2100
_CO2_FRACTION_MAX = 1.5
# Types whose null is a legal settled value, not an empty entry.
_NULLABLE = frozenset(
    {
        "str-or-null",
        "list-str-or-null",
        "scenarios-or-null",
        "co2-fractions-or-null",
        "eur-per-tonne-or-null",
    }
)


def is_all(value: Any) -> bool:
    """True when a frame key is settled to the model's whole default set."""
    return bool(value == ALL)


class SpecsEntry(BaseModel):
    """One settled key: the agreed value and the one-line reason for it."""

    model_config = ConfigDict(extra="forbid")

    value: Any = None
    why: str = ""


class Specs(BaseModel):
    """The specs' top-level shape: schema version plus the settled keys."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str
    keys: dict[str, SpecsEntry] = Field(default_factory=dict)


class KeySpec(BaseModel):
    """One entry in the specs' key vocabulary."""

    id: str
    required_from: Stage | None
    type: str
    values: tuple[str, ...] | None = None
    # For str: the whole value; for list-str: every element.
    pattern: str | None = None
    append_only: bool = False
    # Legal and type-checked for any model, required only where a workflow
    # profile's `specs.keys` lists it.
    profiled: bool = False
    desc: str = ""


KEYS: tuple[KeySpec, ...] = (
    KeySpec(
        id="question",
        required_from="pre-bundle",
        type="str",
        desc="the user's question, in the user's words",
    ),
    KeySpec(
        id="model",
        required_from="pre-bundle",
        type="str",
        desc="the model, decided by geography (step 1 of the decision tree)",
    ),
    KeySpec(
        id="countries",
        required_from="pre-bundle",
        profiled=True,
        type="all-or-list-str",
        pattern=_ISO2_RE,
        desc=(
            '"all" = every country the model covers (the default), or the '
            "ISO-2 codes the study narrows to"
        ),
    ),
    KeySpec(
        id="topic_card",
        required_from="pre-bundle",
        profiled=True,
        type="str",
        desc="the ONE topic card slug the study runs on",
    ),
    KeySpec(
        id="sectors",
        required_from="pre-bundle",
        profiled=True,
        type="all-or-list-str",
        values=(ELECTRICITY_ONLY, *SECTORS),
        desc=(
            '"all" = every sector the model couples (the default), '
            '["electricity"] = power only, or the coupled sectors'
        ),
    ),
    KeySpec(
        id="carriers",
        required_from="pre-bundle",
        profiled=True,
        type="list-str-or-null",
        desc=(
            "carrier card ids the study hinges on, agreed with the user; null = "
            "no carrier in particular, the whole system, the why says why"
        ),
    ),
    KeySpec(
        id="foresight",
        required_from="pre-bundle",
        profiled=True,
        type="enum",
        values=("overnight", "myopic", "perfect"),
        desc="overnight single-year is the default; pathway = a cited method",
    ),
    KeySpec(
        id="planning_horizons",
        required_from="pre-bundle",
        profiled=True,
        type="list-int",
        desc="years; one entry unless a pathway method is cited",
    ),
    KeySpec(
        id="spatial_resolution",
        required_from="pre-bundle",
        profiled=True,
        type="int",
        desc="node count (clustering.cluster_network.n_clusters), with its trade",
    ),
    KeySpec(
        id="temporal_resolution",
        required_from="pre-bundle",
        profiled=True,
        type="str",
        pattern=r"^(hourly|[0-9]+[hd])$",
        desc="hourly or an averaging step like 3h, 24h (clustering.temporal.averaging)",
    ),
    KeySpec(
        id="scenarios",
        required_from="pre-bundle",
        type="scenarios-or-null",
        pattern=SCENARIO_SLUG_RE,
        desc=(
            "the sensitivities: a list of cases, each {name, varies} (a slug and "
            "one sentence on what it changes against the reference), reference "
            "or baseline first, at least two; exactly the bundle's scenarios. "
            "null = one central case answers the question, the why says why"
        ),
    ),
    KeySpec(
        id="emissions_target",
        required_from="pre-bundle",
        profiled=True,
        type="co2-fractions-or-null",
        desc=(
            "the CO2 cap per planning horizon as a fraction of 1990 (pypsa-eur "
            "co2_budget.upper, e.g. {2030: 0.45, 2050: 0.0}); null = an uncapped "
            "run, the why says why"
        ),
    ),
    KeySpec(
        id="carbon_price",
        required_from=None,
        profiled=True,
        type="eur-per-tonne-or-null",
        desc=(
            "a CO2 price per planning horizon in EUR/tCO2 (pypsa-eur "
            "costs.emission_prices.co2, e.g. {2030: 50}); null or absent = no "
            "price; settled beside an uncapped emissions_target when the price "
            "replaces the cap, the why says why"
        ),
    ),
    KeySpec(
        id="extraction",
        required_from="pre-bundle",
        type="str-or-list",
        desc="which numbers answer the question",
    ),
    KeySpec(
        id="policy",
        required_from="pre-bundle",
        type="str-or-null",
        desc=(
            "the policy the study is about, in the user's words (a target, "
            "mandate, subsidy or phase-out); null = no specific policy drives "
            "it, the why says why"
        ),
    ),
    KeySpec(
        id="assumptions",
        required_from=None,
        type="list-str",
        desc=(
            "changed techno-economics only, one per entry: "
            "'<technology> <parameter> <value> <unit> (<horizon>)' for an "
            "absolute value, '<technology> <parameter> +<percent>% (<horizon>)' "
            "for a relative change"
        ),
    ),
    KeySpec(
        id="methods",
        required_from=None,
        type="list-str",
        desc="method spec ids the study cites",
    ),
    KeySpec(
        id="notes",
        required_from=None,
        type="list-str",
        desc=(
            "confirmed facts the runs must respect that no other key holds, one "
            "sentence each, the user's intent, never a config key; the Runner "
            "turns each into a change and says how"
        ),
    ),
    KeySpec(
        id="solved_network",
        required_from=None,
        type="str",
        desc=(
            "the project-relative path of the solved network the study ends on, as "
            "the networks listing shows it, settled before close_study"
        ),
    ),
    KeySpec(
        id="runs",
        required_from=None,
        type="list-str",
        append_only=True,
        desc="oracle run ids only -- the manifests stay the source of truth",
    ),
)


def check_profile_keys(profiles: dict[str, WorkflowProfile]) -> None:
    """Raise `ValueError` when a profile's `specs.keys` names a non-profiled key."""
    profiled = {key.id for key in KEYS if key.profiled}
    for profile in profiles.values():
        bad = [kid for kid in profile.specs.keys if kid not in profiled]
        if bad:
            msg = (
                f"workflow profile {profile.id!r} lists specs keys that are "
                f"unknown or core: {', '.join(bad)}"
            )
            raise ValueError(msg)


check_profile_keys(PROFILES)


def _required_from(key: KeySpec, profile: WorkflowProfile | None) -> Stage | None:
    if key.profiled and (profile is None or key.id not in profile.specs.keys):
        return None
    return key.required_from


def _due(stage: Stage, required_from: Stage | None) -> bool:
    if required_from is None:
        return False
    return _STAGE_ORDER.index(stage) >= _STAGE_ORDER.index(required_from)


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _type_str(spec: KeySpec) -> str:
    if spec.type == "enum" and spec.values:
        return "enum(" + "|".join(spec.values) + ")"
    return spec.type


def _shape_error_str(value: Any, spec: KeySpec) -> str | None:
    if not isinstance(value, str):
        return f"want a string, got {type(value).__name__}"
    if spec.pattern and value.strip() and not re.match(spec.pattern, value.strip()):
        return f"{value!r} does not match {spec.pattern}"
    return None


def _shape_error_enum(value: Any, spec: KeySpec) -> str | None:
    values = spec.values or ()
    if value not in values:
        return f"{value!r} not one of {list(values)}"
    return None


def _shape_error_list_int(value: Any, _spec: KeySpec) -> str | None:
    if not isinstance(value, list) or any(
        not isinstance(x, int) or isinstance(x, bool) for x in value
    ):
        return "want a list of integers (years)"
    return None


def _shape_error_list_str(value: Any, spec: KeySpec) -> str | None:
    if not isinstance(value, list) or any(not _nonempty_str(x) for x in value):
        return "want a list of non-empty strings"
    if spec.pattern:
        for x in value:
            if not re.match(spec.pattern, x.strip()):
                return f"{x!r} does not match {spec.pattern}"
    if spec.values:
        for x in value:
            if x not in spec.values:
                return f"{x!r} not one of {list(spec.values)}"
    return None


def _shape_error_list_str_or_null(value: Any, spec: KeySpec) -> str | None:
    """null (the study hinges on no carrier in particular) or a list of strings."""
    if value is None:
        return None
    return _shape_error_list_str(value, spec)


def _shape_error_all_or_list_str(value: Any, spec: KeySpec) -> str | None:
    """The literal "all" (the model's whole default set) or a list of strings."""
    if is_all(value):
        return None
    if isinstance(value, str):
        return f'want "{ALL}" or a list, got the string {value!r}'
    return _shape_error_list_str(value, spec)


def _shape_error_int(value: Any, _spec: KeySpec) -> str | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return f"want an integer, got {type(value).__name__}"
    return None


def _shape_error_str_or_null(value: Any, _spec: KeySpec) -> str | None:
    if value is not None and not isinstance(value, str):
        return f"want a string or null, got {type(value).__name__}"
    return None


def _shape_error_str_or_list(value: Any, _spec: KeySpec) -> str | None:
    ok = isinstance(value, str) or (
        isinstance(value, list) and all(_nonempty_str(x) for x in value)
    )
    return None if ok else "want a string or a list of non-empty strings"


def _scenario_case_error(case: Any, spec: KeySpec) -> str | None:
    """Why one entry of the scenarios list is not a {name, varies} case."""
    if not isinstance(case, dict) or set(case) != {"name", "varies"}:
        return "each case is a mapping with exactly name and varies"
    name, varies = case["name"], case["varies"]
    if not _nonempty_str(name) or (
        spec.pattern and not re.match(spec.pattern, name.strip())
    ):
        return f"{name!r} is not a case name matching {spec.pattern}"
    if not _nonempty_str(varies):
        return f"{name!r}: say in a sentence what this case varies"
    return None


def _shape_error_scenarios(value: Any, spec: KeySpec) -> str | None:
    """Null for one central case, else two or more {name, varies} cases."""
    if value is None:
        return None
    if not isinstance(value, list):
        return (
            "want a list of cases, each {name: <slug>, varies: <what it changes "
            f"against the reference>}}, or null, got {type(value).__name__}"
        )
    if len(value) == 1:
        return "one case is not a comparison: settle null when one case answers"
    return next((e for e in (_scenario_case_error(c, spec) for c in value) if e), None)


def _shape_error_co2_fractions(value: Any, _spec: KeySpec) -> str | None:
    """Null, or a mapping of planning year to a fraction of 1990 emissions."""
    if value is None:
        return None
    if not isinstance(value, dict):
        return (
            "want a mapping of year to fraction of 1990 emissions "
            f"(e.g. {{2030: 0.45, 2050: 0.0}}) or null, got {type(value).__name__}"
        )
    for year, fraction in value.items():
        if (
            not isinstance(year, int)
            or isinstance(year, bool)
            or not _CO2_YEAR_MIN <= year <= _CO2_YEAR_MAX
        ):
            return f"{year!r} is not a planning year ({_CO2_YEAR_MIN}-{_CO2_YEAR_MAX})"
        if (
            isinstance(fraction, bool)
            or not isinstance(fraction, int | float)
            or not 0 <= fraction <= _CO2_FRACTION_MAX
        ):
            return (
                f"{fraction!r} for {year} is not a fraction of 1990 emissions "
                f"(0 to {_CO2_FRACTION_MAX})"
            )
    return None


def _planning_year(year: Any) -> int | None:
    """The year as an int when it is one in range, as int or digit string."""
    if isinstance(year, bool):
        return None
    if isinstance(year, str) and year.strip().isdigit():
        year = int(year.strip())
    if isinstance(year, int) and _CO2_YEAR_MIN <= year <= _CO2_YEAR_MAX:
        return year
    return None


def _shape_error_co2_price(value: Any, _spec: KeySpec) -> str | None:
    """Null, or a mapping of planning year to a CO2 price in EUR/tCO2."""
    if value is None:
        return None
    if not isinstance(value, dict):
        return (
            "want a mapping of year to CO2 price in EUR/tCO2 "
            f"(e.g. {{2030: 50, 2050: 150}}) or null, got {type(value).__name__}"
        )
    for year, price in value.items():
        if _planning_year(year) is None:
            return f"{year!r} is not a planning year ({_CO2_YEAR_MIN}-{_CO2_YEAR_MAX})"
        if isinstance(price, bool) or not isinstance(price, int | float) or price < 0:
            return f"{price!r} for {year} is not a CO2 price in EUR/tCO2 (0 or more)"
    return None


_SHAPE_CHECKS: dict[str, Callable[[Any, KeySpec], str | None]] = {
    "str": _shape_error_str,
    "enum": _shape_error_enum,
    "list-int": _shape_error_list_int,
    "list-str": _shape_error_list_str,
    "list-str-or-null": _shape_error_list_str_or_null,
    "int": _shape_error_int,
    "str-or-null": _shape_error_str_or_null,
    "str-or-list": _shape_error_str_or_list,
    "all-or-list-str": _shape_error_all_or_list_str,
    "scenarios-or-null": _shape_error_scenarios,
    "co2-fractions-or-null": _shape_error_co2_fractions,
    "eur-per-tonne-or-null": _shape_error_co2_price,
}


def _shape_error(value: Any, spec: KeySpec) -> str | None:
    """Why this value does not fit the key's type, or None if it does.

    Emptiness is reported separately (value-empty), so '' passes here.
    """
    check = _SHAPE_CHECKS.get(spec.type)
    return check(value, spec) if check else None


def _is_empty(value: Any, spec: KeySpec) -> bool:
    """Whether a confirmed key lacks substance, null passing only for nullable types."""
    if value is None:
        return spec.type not in _NULLABLE
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list | dict):
        return not value
    return False


# ── scaffold ─────────────────────────────────────────────────────────────────
def specs_scaffold(profile: WorkflowProfile | None) -> str:
    """Render the empty skeleton a fresh session's specs.yaml starts from."""
    lines = ["# " + ln for ln in textwrap.wrap(_SCAFFOLD_NOTE, width=74)]
    lines += [
        "#",
        "# key vocabulary -- write each as `<id>: {value: ..., why: ...}` under keys:,",
        f"# why capped at {_WHY_MAX_WORDS} words:",
    ]
    for key in KEYS:
        required = _required_from(key, profile)
        flag = "REQUIRED before BUNDLE READY" if required else "optional"
        lines.append(f"#   {key.id:<20} {_type_str(key):<28} {flag}")
        if key.desc:
            lines += [
                "#" + " " * 24 + ln
                for ln in textwrap.wrap(" ".join(key.desc.split()), width=48)
            ]
    lines += ["", f'schema_version: "{_SCHEMA_VERSION}"', "keys: {}"]
    return "\n".join(lines) + "\n"


# ── the check ────────────────────────────────────────────────────────────────
def _parse_top_level(doc: dict[Any, Any], verdict: Verdict) -> dict[Any, Any] | None:
    """Top-level shape checks. Returns the raw keys mapping, or None if unusable."""
    stray = set(doc) - {"schema_version", "keys"}
    if stray:
        verdict.fail(
            "specs-shape",
            "unknown top-level field(s): "
            + ", ".join(sorted(stray))
            + " -- only schema_version and keys belong here",
        )
    if str(doc.get("schema_version")) != _SCHEMA_VERSION:
        verdict.warn(
            "specs-version",
            f"schema_version {doc.get('schema_version')!r}, contract is "
            f"{_SCHEMA_VERSION!r}",
        )

    raw_keys = doc.get("keys")
    if raw_keys is None:
        raw_keys = {}
    if not isinstance(raw_keys, dict):
        verdict.fail("specs-shape", "keys: must be a mapping of <id>: {value, why}")
        return None
    return raw_keys


def _check_entry(
    kid: str, entry: dict[Any, Any], spec: KeySpec, verdict: Verdict
) -> tuple[bool, Any]:
    """Check one key's entry. Returns (legal, value)."""
    value = entry.get("value")
    why = entry.get("why")
    legal = True
    err = _shape_error(value, spec)
    if err:
        verdict.fail("key-shape", f"{kid}: {err}")
        legal = False
    elif _is_empty(value, spec):
        verdict.fail(
            "value-empty",
            f"{kid}: value is empty -- a confirmed key carries substance "
            f"(unsettled means the key does not exist yet)",
        )
        legal = False
    if not isinstance(why, str) or not why.strip():
        verdict.fail(
            "why-missing",
            f"{kid}: no why -- every entry records the one-line reason "
            f"the user agreed to this value",
        )
    elif len(why.split()) > _WHY_MAX_WORDS:
        verdict.fail(
            "why-too-long",
            f"{kid}: why has {len(why.split())} words, cap is "
            f"{_WHY_MAX_WORDS} -- one line, not a paragraph",
        )
    return legal, value


def _check_entries(
    raw_keys: dict[Any, Any], vocab: dict[str, KeySpec], verdict: Verdict
) -> dict[str, Any]:
    """Check every entry against the vocabulary. Returns id -> value for legal ones."""
    entries: dict[str, Any] = {}
    for kid, entry in raw_keys.items():
        if kid not in vocab:
            verdict.fail(
                "key-unknown",
                f"{kid!r} is not in the vocabulary -- legal keys: " + ", ".join(vocab),
            )
            continue
        if not isinstance(entry, dict) or set(entry) - {"value", "why"}:
            verdict.fail(
                "specs-shape",
                f"{kid}: each entry is a mapping with exactly value and why",
            )
            continue
        legal, value = _check_entry(kid, entry, vocab[kid], verdict)
        if legal:
            entries[kid] = value
    return entries


def _check_stage_requirements(
    stage: Stage,
    raw_keys: dict[Any, Any],
    entries: dict[str, Any],
    verdict: Verdict,
    profile: WorkflowProfile | None,
) -> None:
    for key in KEYS:
        if not _due(stage, _required_from(key, profile)):
            continue
        if key.id in entries:
            verdict.ok(f"key-{key.id}", f"{entries[key.id]!r}")
        elif key.id not in raw_keys:
            verdict.fail(
                "key-missing",
                f"{key.id!r} is not settled -- an unsettled item is a "
                f"conversation to have, not a default to assume silently",
            )
        # present-but-illegal entries already failed in _check_entries


def _check_cross_keys(
    entries: dict[str, Any], verdict: Verdict, profile: WorkflowProfile | None
) -> None:
    """Cross-key agreements: one horizon when overnight, a node per country."""
    horizons = entries.get("planning_horizons")
    if (
        profile is not None
        and profile.specs.single_horizon_overnight
        and entries.get("foresight") == "overnight"
        and isinstance(horizons, list)
        and len(horizons) != 1
    ):
        verdict.fail(
            "horizons-foresight",
            f"foresight = overnight but planning_horizons = {horizons}: "
            f"{profile.display_name} solves one year overnight -- keep one "
            "horizon, make the years scenarios, or cite a pathway method",
        )
    countries = entries.get("countries")
    nodes = entries.get("spatial_resolution")
    if countries is None or not isinstance(nodes, int):
        return
    if is_all(countries):
        floor = profile.specs.min_nodes_all_countries if profile else None
        if profile and floor is not None and nodes < floor:
            verdict.fail(
                "nodes-below-countries",
                f"spatial_resolution = {nodes} but countries = all: "
                f"{profile.display_name} "
                "needs at least one node per country per synchronous area, "
                f"{floor} for its full country set "
                "-- raise the node count or narrow the countries",
            )
        return
    if nodes < len(countries):
        verdict.fail(
            "nodes-below-countries",
            f"spatial_resolution = {nodes} but the study covers "
            f"{len(countries)} countries: the model needs at least one node "
            "per country per synchronous area -- raise the node count or "
            "narrow the countries",
        )


def settled_entries(text: str) -> dict[str, Any]:
    """Every settled key's value by id, empty when unparsable. Lenient by design."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    if not isinstance(doc, dict):
        return {}
    keys = doc.get("keys")
    if not isinstance(keys, dict):
        return {}
    return {
        str(kid): entry.get("value")
        for kid, entry in keys.items()
        if isinstance(entry, dict)
    }


def settled_value(text: str, key_id: str) -> Any | None:
    """One settled key's value, or None when unsettled or unparsable."""
    return settled_entries(text).get(key_id)


def runs_rewrite(old_text: str, new_text: str) -> str | None:
    """A message when the settled `runs` list is rewritten rather than appended to.

    With a non-empty settled list in the old text, the new text must parse and
    carry a settled list that starts with the old one; an unparsable text or a
    dropped `runs` or `keys` is a rewrite too. An unparsable, unsettled or
    empty old side gives None.
    """
    old = settled_value(old_text, "runs")
    if not isinstance(old, list) or not old:
        return None
    new = settled_value(new_text, "runs")
    if isinstance(new, list) and new[: len(old)] == old:
        return None
    return (
        f"runs is append-only: {old} must stay, in order, at the start of the "
        f"list, got {new if isinstance(new, list) else 'no runs list'} "
        "-- add new run ids at the end"
    )


def check_specs(sdir: Path, stage: Stage, profile: WorkflowProfile | None) -> Verdict:
    """Validate sdir/specs.yaml against KEYS for the given stage. Pure."""
    verdict = Verdict(checker="specs")
    specs_path = sdir / "specs.yaml"
    if not specs_path.is_file():
        verdict.fail(
            "specs-missing",
            "specs.yaml does not exist -- write specs_scaffold()'s output there first",
        )
        return verdict

    try:
        doc = yaml.safe_load(specs_path.read_text())
    except yaml.YAMLError as e:
        verdict.fail("specs-unparseable", f"specs.yaml does not parse: {e}")
        return verdict
    if not isinstance(doc, dict):
        verdict.fail(
            "specs-shape", "top level must be a mapping (schema_version + keys)"
        )
        return verdict

    raw_keys = _parse_top_level(doc, verdict)
    if raw_keys is None:
        return verdict

    vocab = {key.id: key for key in KEYS}
    entries = _check_entries(raw_keys, vocab, verdict)
    _check_cross_keys(entries, verdict, profile)
    _check_stage_requirements(stage, raw_keys, entries, verdict, profile)
    return verdict
