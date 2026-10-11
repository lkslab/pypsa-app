"""The config-static check: does a bundle's config surface actually exist,
type-check, and get read by the model?

Restructures zygon's referee/check_config.py (CLI-only, no importable seam)
into one pure function over explicit roots: `model_root` (a model repo
checkout) and `knowledge_root` (a knowledge base checkout, or None/unfetched
when unavailable -- every citation check then becomes a SKIP, never a
crash). For every config change in the folded bundle: the dotted key must
exist in the model's default config, the new value's type must match the
default's, and the key must have a live consumer (grepped, never invented --
the worst silent failure is a dead key that lets the run succeed while
quietly ignoring the change). `justified_by` is resolved through
referee.citations, the shared citation resolver. The cited card's
`levers` must cover the changed key (WARN only -- a card key may record a
parent path) and the cited rung must sit on the card's `boundary` ladder
for this model (FAIL if the ladder omits it, WARN if the card carries no
ladder at all). method_payload changes are citation-checked the same way
through load_method. Their payload materialization and patch application
(zygon shells out to `patch`) are deferred to phase 4, so each emits a SKIP
finding naming that.

Ported from zygon's referee/check_config.py and referee/common.py
(type_compatible, grep_consumers, lever_covers, the boundary-ladder half of
citation_check, the carrier lookup). `fold` lives in bundle.py, shared with other
checkers. Citation resolution lives in referee/citations.py, shared with
network_asserts.py. Not ported: the kind-rung matrix half of
citation_check (already enforced bundle-wide in bundle.py's
kind-rung-mismatch check), payload_patched_config and
grep_payload_consumers (method payload materialization, deferred),
check_anchor_drift (submodule SHA check, out of scope for a pure function
over explicit roots), and the CLI/--json surface.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

from agent_contract.knowledge import Model
from pypsa_app.backend.referee.bundle import (
    Bundle,
    ConfigChange,
    MethodPayloadChange,
    fold,
)
from pypsa_app.backend.referee.citations import (
    SPECS_BOOK,
    Lever,
    knowledge_available,
    resolve_carrier_section,
    resolve_method_section,
    resolve_specs_citation,
)
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.workflows.profile import (
    GENERIC_CONFIG,
    ConfigLayout,
    WorkflowProfile,
)

_NO_KNOWLEDGE = "citation not checked -- no knowledge base covers this workflow"
_GREP_CAP = 25
_MISSING = object()

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}
# Stands for an `additionalProperties: true` block, which admits every key below it.
_OPEN: dict[str, Any] = {"additionalProperties": True}
# Admitted through an open block by the default config alone: no schema type.
_GATED: dict[str, Any] = {"additionalProperties": True}


def type_compatible(default: Any, value: Any) -> bool:
    """Is `value` a legal replacement for a default of this shape?

    Ported verbatim from zygon's check_config.type_compatible. Bool is its
    own type (never numeric-compatible), plain numbers cross int/float, and a
    list value against a scalar default is a fan-out (several config keys
    accept scalar OR list-of-scalar) checked element-wise.
    """
    if default is None or value is None:
        return True
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, int | float) and isinstance(value, int | float):
        return True
    if isinstance(value, list) and not isinstance(default, list) and value:
        return all(type_compatible(default, el) for el in value)
    return type(default) is type(value)


def lever_covers(levers: list[Lever], key: str) -> str | None:
    """Which of a carrier section's levers covers `key`, or None.

    A cover is an exact match or a prefix relation in either direction (a
    lever may record a parent path). Ported verbatim from zygon's
    common.lever_covers, over the carrier schema's `levers` list of
    `{key, effect, default, provenance}` entries.
    """
    for lever in levers:
        lk = lever.key
        if key == lk or key.startswith(lk + ".") or lk.startswith(key + "."):
            return lk
    return None


def _dict_key(node: dict[Any, Any], part: str) -> Any:
    """YAML parses unquoted numeric keys as ints, but a dotted path segment is
    a string. Resolve the string part to the int key when that is what the
    default config actually holds. Ported from zygon's common._dict_key."""
    if part in node:
        return part
    if part.lstrip("-").isdigit():
        as_int = int(part)
        return as_int if as_int in node or part not in node else part
    return part


def _deep_get(cfg: Any, dotted: str) -> Any:
    """Ported from zygon's common.deep_get. Returns _MISSING, not None, for
    an absent path -- a config key legitimately defaults to null."""
    node = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return _MISSING
        key = _dict_key(node, part)
        if key not in node:
            return _MISSING
        node = node[key]
    return node


def _load_default_config(
    model_root: Path, layout: ConfigLayout, *, profiled: bool, verdict: Verdict
) -> dict[str, Any] | None:
    """The workflow's key-existence source: the first present default config.

    Without a profile, the first present installed config stands in when no
    default exists.
    """
    candidates = layout.defaults if profiled else (*layout.defaults, *layout.installed)
    for rel in candidates:
        candidate = model_root / rel
        if not candidate.is_file():
            continue
        try:
            doc = yaml.safe_load(candidate.read_text())
        except yaml.YAMLError as e:
            verdict.fail("config-default-unparseable", f"{rel}: {e}")
            return None
        if not isinstance(doc, dict):
            verdict.warn(
                "config-default-shape",
                f"{rel}: top level is not a mapping -- key checks skipped",
            )
            return None
        return doc
    if profiled:
        verdict.warn(
            "config-default-missing",
            "no default config in the workflow checkout -- is it checked out?",
        )
    else:
        verdict.warn(
            "config-default-missing",
            "no default config in this workflow -- config keys not checked",
        )
    return None


def _load_default_schema(
    model_root: Path, layout: ConfigLayout, verdict: Verdict
) -> dict[str, Any] | None:
    """The workflow's config JSON schema, None when none is declared, absent
    or unreadable.

    An absent declared one records `schema-skip`, an unreadable one fails
    `schema-unparseable`.
    """
    rel = layout.schema_file
    if rel is None:
        return None
    candidate = model_root / rel
    if not candidate.is_file():
        verdict.skip(
            "schema-skip",
            f"no {rel} in the model checkout -- keys "
            "checked against the default config instead",
        )
        return None
    try:
        doc = json.loads(candidate.read_text())
    except (OSError, ValueError) as e:
        verdict.fail("schema-unparseable", f"{rel}: {e}")
        return None
    if not isinstance(doc, dict):
        verdict.fail("schema-unparseable", f"{rel}: top level is not an object")
        return None
    return doc


def _resolve_ref(schema: dict[str, Any], node: Any) -> dict[str, Any] | None:
    """The node with its local `$ref` chain followed, or None when it is not
    a schema object or the ref does not resolve."""
    for _ in range(32):
        if not isinstance(node, dict):
            return None
        ref = node.get("$ref")
        if not isinstance(ref, str):
            return node
        target: Any = schema
        for part in ref.removeprefix("#/").split("/"):
            if not isinstance(target, dict) or part not in target:
                return None
            target = target[part]
        node = target
    return None


def _branches(schema: dict[str, Any], node: dict[str, Any]) -> list[dict[str, Any]]:
    """The node plus its anyOf/oneOf alternatives, refs resolved, nested
    alternatives flattened."""
    out = [node]
    for alt in node.get("anyOf") or node.get("oneOf") or []:
        resolved = _resolve_ref(schema, alt)
        if resolved is not None:
            out.extend(_branches(schema, resolved))
    return out


def _child_node(
    schema: dict[str, Any],
    branch: dict[str, Any],
    part: str,
    dotted: str,
    default_cfg: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """The node one segment of the dotted key lands on under one branch."""
    props = branch.get("properties")
    extra = branch.get("additionalProperties")
    if isinstance(props, dict) and part in props:
        return _resolve_ref(schema, props[part])
    if isinstance(extra, dict):
        return _resolve_ref(schema, extra)
    if extra is not True:
        return None
    if props and default_cfg is not None:
        return _GATED if _deep_get(default_cfg, dotted) is not _MISSING else None
    return _OPEN


def _schema_nodes(
    schema: dict[str, Any],
    dotted: str,
    default_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The schema nodes a dotted key lands on, empty when not admitted.

    An `additionalProperties: true` block that also names properties admits
    only a key whose full dotted path is in the default config, and returns
    `_GATED`: the schema says nothing about its value, so the caller falls
    back to the default's type.
    """
    frontier: list[dict[str, Any]] = [schema]
    for part in dotted.split("."):
        nxt: list[dict[str, Any]] = []
        for node in frontier:
            if node is _GATED:
                nxt.append(_GATED)
                continue
            for branch in _branches(schema, node):
                child = _child_node(schema, branch, part, dotted, default_cfg)
                if child is not None:
                    nxt.append(child)
        if not nxt:
            return []
        frontier = nxt
    return frontier


def _branch_allows(branch: dict[str, Any], value: Any) -> bool:
    """Whether one resolved anyOf/oneOf branch accepts `value`."""
    if "const" in branch:
        return bool(branch["const"] == value)
    if "enum" in branch:
        return value in branch["enum"]
    types = branch.get("type")
    for name in types if isinstance(types, list) else [types]:
        accepted = _JSON_TYPES.get(str(name), ())
        if isinstance(value, bool):
            if bool in accepted:
                return True
        elif accepted and isinstance(value, accepted) and bool not in accepted:
            return True
    return False


def _schema_allows(
    schema: dict[str, Any], nodes: list[dict[str, Any]], value: Any
) -> bool:
    """Whether some anyOf/oneOf branch of the nodes accepts `value`.

    A branch's `const` or `enum` decides before its `type`.
    """
    for node in nodes:
        if node is _OPEN:
            return True
        if node is _GATED:
            continue
        for alt in node.get("anyOf") or node.get("oneOf") or []:
            branch = _resolve_ref(schema, alt)
            if branch is not None and _branch_allows(branch, value):
                return True
    return False


def _grep_consumers(model_root: Path, token: str, cap: int = _GREP_CAP) -> list[str]:
    """Model-relative paths of files that read `token` (word-boundary), the
    dead-key oracle -- the worst silent failure is a config key nothing
    reads.

    Ported from zygon's common.grep_consumers. Pure Python file reads, no
    shelling out and no glob-as-subprocess.
    """
    pattern = re.compile(r"\b" + re.escape(token) + r"\b")
    files: list[Path] = []
    snakefile = model_root / "Snakefile"
    if snakefile.is_file():
        files.append(snakefile)
    for sub in ("scripts", "rules"):
        sub_root = model_root / sub
        if sub_root.is_dir():
            files.extend(
                p
                for p in sub_root.rglob("*")
                if p.is_file()
                and (p.suffix in (".py", ".smk") or p.name == "Snakefile")
            )

    hits: list[str] = []
    for f in files:
        try:
            text = f.read_text(errors="ignore")
        except OSError:
            continue
        if pattern.search(text):
            hits.append(str(f.relative_to(model_root)))
            if len(hits) >= cap:
                break
    return hits


def _check_key(
    addr: str,
    key: str,
    value: Any,
    default_cfg: dict[str, Any] | None,
    schema: dict[str, Any] | None,
    verdict: Verdict,
) -> None:
    """The key exists and its value fits.

    The schema decides existence, except that under named properties beside
    `additionalProperties: true` the default config decides too. Without a
    schema the default config decides. A key the default lacks gets no type check.
    """
    default = _MISSING if default_cfg is None else _deep_get(default_cfg, key)
    nodes: list[dict[str, Any]] = []
    if schema is not None:
        nodes = _schema_nodes(schema, key, default_cfg)
        if not nodes:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' is not in the model's config schema -- "
                "never introduce a new key",
            )
            return
        verdict.ok("key-exists", f"{addr}: '{key}' found in the config schema")
    elif default_cfg is not None:
        if default is _MISSING:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' does not exist in the model's default "
                "config -- never introduce a new key",
            )
            return
        verdict.ok("key-exists", f"{addr}: '{key}' found (default: {default!r})")

    if default is _MISSING:
        return
    if not type_compatible(default, value) and not (
        schema is not None and _schema_allows(schema, nodes, value)
    ):
        verdict.fail(
            "type-mismatch",
            f"{addr}: '{key}' default is {type(default).__name__} but "
            f"new value {value!r} is {type(value).__name__}",
        )


@dataclass(frozen=True)
class _Context:
    """What every config change is checked against."""

    model_root: Path
    knowledge_model: Model | None
    default_cfg: dict[str, Any] | None
    schema: dict[str, Any] | None
    knowledge_root: Path | None
    specs: Mapping[str, Any] | None
    workflow_sha: str | None


def _check_config_change(
    addr: str, change: ConfigChange, ctx: _Context, verdict: Verdict
) -> None:
    key = change.payload.key
    value = change.payload.value

    _check_key(addr, key, value, ctx.default_cfg, ctx.schema, verdict)

    if ctx.model_root.is_dir():
        leaf = key.split(".")[-1] if key else ""
        hits = _grep_consumers(ctx.model_root, leaf) if leaf else []
        if not hits:
            verdict.fail(
                "dead-key",
                f"{addr}: no script/rule reads '{leaf}' -- the run would "
                "succeed while silently ignoring this change",
            )
        else:
            verdict.ok(
                "live-consumer",
                f"{addr}: '{leaf}' read by {len(hits)} file(s), e.g. {hits[0]}",
            )
    else:
        verdict.warn(
            "no-model-checkout",
            f"{addr}: model checkout absent -- consumer check skipped",
        )

    if change.justified_by.book == SPECS_BOOK:
        resolve_specs_citation(addr, change.justified_by, ctx.specs, verdict)
        return

    if ctx.knowledge_model is None:
        verdict.skip("citation-skip", f"{addr}: {_NO_KNOWLEDGE}")
        return
    if not knowledge_available(ctx.knowledge_root):
        verdict.skip(
            "citation-skip",
            f"{addr}: citation not checked -- knowledge base unavailable",
        )
        return

    section = resolve_carrier_section(
        addr,
        change.justified_by,
        ctx.knowledge_model,
        cast("Path", ctx.knowledge_root),
        verdict,
        ctx.workflow_sha,
    )
    if section is None:
        return
    lk = lever_covers(section.levers, key)
    if lk:
        verdict.ok("lever-match", f"{addr}: '{key}' covered by card lever '{lk}'")
    else:
        verdict.warn(
            "not-in-levers",
            f"{addr}: '{key}' not among the cited card's levers -- either "
            "the card is incomplete or the citation is loose",
        )


def _check_method_payload_change(
    addr: str,
    change: MethodPayloadChange,
    knowledge_model: Model | None,
    knowledge_root: Path | None,
    workflow_sha: str | None,
    verdict: Verdict,
) -> None:
    if change.payload.method != change.justified_by.card:
        verdict.fail(
            "payload-method-mismatch",
            f"{addr}: method_payload materializes '{change.payload.method}' but "
            f"cites '{change.justified_by.card}' -- they must be the same spec",
        )

    if knowledge_model is None:
        verdict.skip("citation-skip", f"{addr}: {_NO_KNOWLEDGE}")
        return
    if not knowledge_available(knowledge_root):
        verdict.skip(
            "citation-skip",
            f"{addr}: citation not checked -- knowledge base unavailable",
        )
        return

    section = resolve_method_section(
        addr,
        change.justified_by,
        knowledge_model,
        cast("Path", knowledge_root),
        verdict,
        workflow_sha,
    )
    if section is not None:
        verdict.ok("citation", f"{addr}: methods/{change.justified_by.card} resolves")
    verdict.skip(
        "payload-deferred",
        f"{addr}: payload materialization and patch application for "
        f"'{change.payload.method}' are deferred to phase 4",
    )


def check_config_static(
    bundle: Bundle,
    model_root: Path,
    knowledge_root: Path | None,
    *,
    specs: Mapping[str, Any] | None = None,
    workflow_sha: str | None = None,
    profile: WorkflowProfile | None,
) -> Verdict:
    """Validate the folded bundle's config surface. Pure: bundle, roots, the
    settled specs and the project's workflow sha in, verdict out."""
    verdict = Verdict(checker="config-static")
    changes = fold(bundle)
    config_changes = [(a, c) for a, c in changes if isinstance(c, ConfigChange)]
    method_changes = [(a, c) for a, c in changes if isinstance(c, MethodPayloadChange)]

    if not config_changes and not method_changes:
        verdict.skip(
            "no-config-changes", "nothing of kind 'config' or 'method_payload' in scope"
        )
        return verdict

    layout = profile.config if profile else GENERIC_CONFIG
    default_cfg = (
        _load_default_config(
            model_root, layout, profiled=profile is not None, verdict=verdict
        )
        if config_changes
        else None
    )
    schema = (
        _load_default_schema(model_root, layout, verdict) if config_changes else None
    )
    knowledge_model = profile.knowledge_model if profile else None

    ctx = _Context(
        model_root,
        knowledge_model,
        default_cfg,
        schema,
        knowledge_root,
        specs,
        workflow_sha,
    )
    for addr, change in config_changes:
        _check_config_change(addr, change, ctx, verdict)

    for addr, method_change in method_changes:
        _check_method_payload_change(
            addr, method_change, knowledge_model, knowledge_root, workflow_sha, verdict
        )

    return verdict
