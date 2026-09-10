"""The tracker contract: typed Python spec for zygon's contracts/TRACKER.schema.yaml.

tracker.yaml is the interview's settled study framing as typed, confirmed-only
keys: value plus a one-line why per entry. `KEYS` transcribes the schema's key
vocabulary (order, type, stage requiredness) so it exists exactly once,
`tracker_scaffold` renders the skeleton a fresh session starts from, and
`check_tracker` is the pure oracle (session dir plus stage in, `Verdict` out).

Ported from zygon's referee/check_tracker.py, replacing the loaded YAML dict
schema with the KEYS spec below and the print-based Report with Verdict.

Not ported: the baselines/<model> variant-existence WARN and the
runs id pattern WARN (both encode zygon's own runspace conventions, and runs
wiring is a later phase here), the baseline-unwritten FAIL (the consistency
check here only compares against baseline.txt when the file exists -- the
reverse direction, baseline.txt content with no settled resolution_variant,
is a WARN, ported), and the --init/--repair CLI (callers own writing
tracker_scaffold()'s output to disk).
"""

import re
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.referee.verdict import Stage, Verdict

_SCHEMA_VERSION = "1"
_WHY_MAX_WORDS = 20
_STAGE_ORDER: tuple[Stage, ...] = ("scoping", "pre-bundle", "post-oracle")
_SCAFFOLD_NOTE = (
    "confirmed study framing only. Write a key the moment the user "
    "confirms it, value plus a one-line why, and never before. Open "
    "questions live in the conversation, not here."
)


class TrackerEntry(BaseModel):
    """One settled key: the agreed value and the one-line reason for it."""

    model_config = ConfigDict(extra="forbid")

    value: Any = None
    why: str = ""


class Tracker(BaseModel):
    """The tracker's top-level shape: schema version plus the settled keys."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str
    keys: dict[str, TrackerEntry] = Field(default_factory=dict)


class KeySpec(BaseModel):
    """One entry in the tracker's key vocabulary."""

    id: str
    required_from: Stage | None
    type: str
    values: tuple[str, ...] | None = None
    pattern: str | None = None
    append_only: bool = False
    baseline_consistency: bool = False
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
        type="enum",
        values=("pypsa-eur", "pypsa-earth"),
        desc="the model, decided by geography (step 1 of the decision tree)",
    ),
    KeySpec(
        id="country",
        required_from="pre-bundle",
        type="str",
        pattern=r"^[A-Z]{2}$",
        desc="ISO-2 study country",
    ),
    KeySpec(
        id="topic_card",
        required_from="pre-bundle",
        type="str",
        desc="the ONE topic card slug the study runs on",
    ),
    KeySpec(
        id="carriers",
        required_from=None,
        type="list-str",
        desc="carrier card ids the study hinges on, agreed with the user",
    ),
    KeySpec(
        id="foresight",
        required_from="pre-bundle",
        type="enum",
        values=("overnight", "myopic", "perfect"),
        desc="overnight single-year is the default; pathway = a cited method",
    ),
    KeySpec(
        id="planning_horizons",
        required_from="pre-bundle",
        type="list-int",
        desc="years; one entry unless a pathway method is cited",
    ),
    KeySpec(
        id="resolution_variant",
        required_from="pre-bundle",
        type="str",
        pattern=r"^(default|config\.[a-z0-9]+\.yaml)$",
        baseline_consistency=True,
        desc='baseline ("default") or a named country/resolution variant file',
    ),
    KeySpec(
        id="emissions_target",
        required_from="pre-bundle",
        type="str-or-null",
        desc="the agreed target, or null = explicit absence (the why says why)",
    ),
    KeySpec(
        id="extraction",
        required_from="pre-bundle",
        type="str-or-list",
        desc="which numbers answer the question",
    ),
    KeySpec(
        id="assumptions",
        required_from=None,
        type="list-str",
        desc="signed-off techno-economics, one agreed value per entry",
    ),
    KeySpec(
        id="methods",
        required_from=None,
        type="list-str",
        desc="method spec ids the study cites",
    ),
    KeySpec(
        id="runs",
        required_from=None,
        type="list-str",
        append_only=True,
        desc="oracle run ids only -- the manifests stay the source of truth",
    ),
)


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


def _shape_error_list_str(value: Any, _spec: KeySpec) -> str | None:
    if not isinstance(value, list) or any(not _nonempty_str(x) for x in value):
        return "want a list of non-empty strings"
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


_SHAPE_CHECKS: dict[str, Callable[[Any, KeySpec], str | None]] = {
    "str": _shape_error_str,
    "enum": _shape_error_enum,
    "list-int": _shape_error_list_int,
    "list-str": _shape_error_list_str,
    "str-or-null": _shape_error_str_or_null,
    "str-or-list": _shape_error_str_or_list,
}


def _shape_error(value: Any, spec: KeySpec) -> str | None:
    """Why this value does not fit the key's type, or None if it does.

    Emptiness is reported separately (value-empty), so '' passes here.
    """
    check = _SHAPE_CHECKS.get(spec.type)
    return check(value, spec) if check else None


def _is_empty(value: Any, spec: KeySpec) -> bool:
    """A confirmed key carries substance.

    null is legal only where the type says so (explicit absence, the why
    says why).
    """
    if value is None:
        return spec.type != "str-or-null"
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not value
    return False


# ── scaffold ─────────────────────────────────────────────────────────────────
def tracker_scaffold() -> str:
    """Render the empty skeleton a fresh session's tracker.yaml starts from."""
    lines = ["# " + ln for ln in textwrap.wrap(_SCAFFOLD_NOTE, width=74)]
    lines += [
        "#",
        "# key vocabulary -- write each as `<id>: {value: ..., why: ...}` under keys:,",
        f"# why capped at {_WHY_MAX_WORDS} words:",
    ]
    for key in KEYS:
        flag = "REQUIRED before BUNDLE READY" if key.required_from else "optional"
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
            "tracker-shape",
            "unknown top-level field(s): "
            + ", ".join(sorted(stray))
            + " -- only schema_version and keys belong here",
        )
    if str(doc.get("schema_version")) != _SCHEMA_VERSION:
        verdict.warn(
            "tracker-version",
            f"schema_version {doc.get('schema_version')!r}, contract is "
            f"{_SCHEMA_VERSION!r}",
        )

    raw_keys = doc.get("keys")
    if raw_keys is None:
        raw_keys = {}
    if not isinstance(raw_keys, dict):
        verdict.fail("tracker-shape", "keys: must be a mapping of <id>: {value, why}")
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
                "tracker-shape",
                f"{kid}: each entry is a mapping with exactly value and why",
            )
            continue
        legal, value = _check_entry(kid, entry, vocab[kid], verdict)
        if legal:
            entries[kid] = value
    return entries


def _check_stage_requirements(
    stage: Stage, raw_keys: dict[Any, Any], entries: dict[str, Any], verdict: Verdict
) -> None:
    for key in KEYS:
        if not _due(stage, key.required_from):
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


def _check_baseline(sdir: Path, entries: dict[str, Any], verdict: Verdict) -> None:
    """resolution_variant vs baseline.txt, the file the driver reads.

    Only checked when baseline.txt exists, nothing to compare against
    otherwise. An empty baseline.txt line is consistent with a "default"
    resolution_variant (nothing written yet is not yet a mismatch), and
    content with no settled resolution_variant WARNs rather than FAILs --
    the file exists ahead of the tracker catching up.
    """
    variant = entries.get("resolution_variant")
    baseline_path = sdir / "baseline.txt"
    if not baseline_path.is_file():
        return
    line = baseline_path.read_text().strip()
    if variant is not None:
        if line != variant and not (variant == "default" and not line):
            verdict.fail(
                "baseline-mismatch",
                f"tracker resolution_variant is {variant!r} but baseline.txt "
                f"says {line!r} -- the driver reads baseline.txt; keep the two "
                f"identical",
            )
    elif line:
        verdict.warn(
            "baseline-mismatch",
            f"baseline.txt says {line!r} but the tracker has no "
            f"resolution_variant -- record the agreed variant",
        )


def settled_value(text: str, key_id: str) -> Any | None:
    """One settled key's value, or None when unsettled or unparsable.

    Lenient by design. The strict shape check is `check_tracker`'s job.
    This is a plain lookup for callers that just need a value.
    """
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(doc, dict):
        return None
    keys = doc.get("keys")
    if not isinstance(keys, dict):
        return None
    entry = keys.get(key_id)
    if not isinstance(entry, dict):
        return None
    return entry.get("value")


def check_tracker(sdir: Path, stage: Stage) -> Verdict:
    """Validate sdir/tracker.yaml against KEYS for the given stage. Pure."""
    verdict = Verdict(checker="tracker")
    tracker_path = sdir / "tracker.yaml"
    if not tracker_path.is_file():
        verdict.fail(
            "tracker-missing",
            "tracker.yaml does not exist -- write tracker_scaffold()'s "
            "output there first",
        )
        return verdict

    try:
        doc = yaml.safe_load(tracker_path.read_text())
    except yaml.YAMLError as e:
        verdict.fail("tracker-unparseable", f"tracker.yaml does not parse: {e}")
        return verdict
    if not isinstance(doc, dict):
        verdict.fail(
            "tracker-shape", "top level must be a mapping (schema_version + keys)"
        )
        return verdict

    raw_keys = _parse_top_level(doc, verdict)
    if raw_keys is None:
        return verdict

    vocab = {key.id: key for key in KEYS}
    entries = _check_entries(raw_keys, vocab, verdict)
    _check_stage_requirements(stage, raw_keys, entries, verdict)
    _check_baseline(sdir, entries, verdict)
    return verdict
