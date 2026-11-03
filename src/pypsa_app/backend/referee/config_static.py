"""The config-static check: does a bundle's config surface actually exist,
type-check, and get read by the model?

Restructures zygon's referee/check_config.py (CLI-only, no importable seam)
into one pure function over explicit roots: `model_root` (a model repo
checkout) and `knowledge_root` (a knowledge base checkout, or None/unfetched
when unavailable -- every citation check then becomes a SKIP, never a
crash). For every config change the fold would apply -- the bundle's common
changes, every scenario's own changes, and the config entries the cited
method cards bring with them -- the dotted key must exist in the model's
default config, the new value's type must match the default's (or a branch
of the model's JSON schema where the default config's own shape is only one
of several the key accepts), and the key must have a live consumer (grepped,
never invented -- the worst silent failure is a dead key that lets the run
succeed while quietly ignoring the change).

`justified_by` is resolved by book. A carrier book goes through
referee.citations: the cited card's `levers` must cover the changed key
(WARN only -- a lever key may record a parent path) and the cited rung must
sit on the card's `boundary` ladder for this model (FAIL if the ladder omits
it, WARN if the card carries no ladder at all). The `methods` book resolves
the method card and requires the bundle to list it under `methods`, so its
own entries are folded in. The `specs` book is a study-frame citation,
checked against the specs by referee.frame, not here.

The config surface is the checkout plus the staged submission: `layers`, the
parsed config fragments the cited methods' payloads ship (in merge order),
deep-merge over the default config, and `consumers`, the staged rule and
script texts (submission-relative path to text), are scanned beside the
checkout's own files. A payload fragment or rule introduces keys and
consumers the checkout alone does not have (zygon's payload_patched_config
and grep_payload_consumers, over text the caller already staged instead of
a temp copy and a subprocess). Staged paths never collide with checkout
paths, so nothing shadows.

Ported from zygon's referee/check_config.py and referee/common.py
(type_compatible, grep_consumers, lever_covers, the boundary-ladder half of
citation_check, find_carrier). Not ported: the kind-rung matrix half of
citation_check (already enforced bundle-wide in bundle.py's
kind-rung-mismatch check), check_anchor_drift (the anchor check lives in
referee.citations, over the project's recorded workflow sha), and the
CLI/--json surface.
"""

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import yaml

from agent_contract.knowledge import Model
from pypsa_app.backend.referee.bundle import (
    Bundle,
    ConfigChange,
    effective_scenarios,
    fold,
    fold_scenario,
    scenario_iteration_id,
)
from pypsa_app.backend.referee.citations import (
    METHODS_BOOK,
    SPECS_BOOK,
    knowledge_available,
    resolve_carrier_section,
    resolve_method_section,
)
from pypsa_app.backend.referee.config_semantics import check_config_semantics
from pypsa_app.backend.referee.methods import method_config_changes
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


def lever_covers(levers: list[dict[str, Any]], key: str) -> str | None:
    """Which of a carrier section's levers covers `key`, or None.

    A cover is an exact match or a prefix relation in either direction (a
    lever may record a parent path). Ported verbatim from zygon's
    common.lever_covers, over the real carrier-card schema's `levers` list of
    `{key, effect, default, provenance}` dicts.
    """
    for lever in levers:
        lk: str = lever.get("key", "")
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


def _merge_layer(base: Mapping[str, Any], layer: Mapping[str, Any]) -> dict[str, Any]:
    """Recursive dict merge, the layer wins; lists and scalars replace.

    Twin of `model_profile.deep_merge`, which this module cannot import
    (import direction).
    """
    out = dict(base)
    for key, value in layer.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _merge_layer(out[key], value)
        else:
            out[key] = value
    return out


def _load_default_config(
    model_root: Path,
    layout: ConfigLayout,
    verdict: Verdict,
    layers: Sequence[Mapping[str, Any]],
    *,
    profiled: bool,
) -> dict[str, Any] | None:
    """The workflow's key-existence source: the first present default config,
    with the staged payload `layers` deep-merged over it in order.

    Without a profile, the first present installed config stands in when no
    default exists.
    """
    candidates = layout.defaults if profiled else (*layout.defaults, *layout.installed)
    for rel in candidates:
        candidate = model_root / rel
        if not candidate.is_file():
            continue
        text = candidate.read_text()
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as e:
            verdict.fail("config-default-unparseable", f"{rel}: {e}")
            return None
        if not isinstance(doc, dict):
            verdict.warn(
                "config-default-shape",
                f"{rel}: top level is not a mapping -- key checks skipped",
            )
            return None
        for layer in layers:
            doc = _merge_layer(doc, layer)
        return cast("dict[str, Any]", doc)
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

    A branch's `const` or `enum` decides before its `type`. A node without
    alternatives is its own branch: a bare `{type: number}` admits a number
    and refuses a string.
    """
    for node in nodes:
        if node is _OPEN:
            return True
        if node is _GATED:
            continue
        alts = node.get("anyOf") or node.get("oneOf")
        if not alts:
            if _branch_allows(node, value):
                return True
            continue
        for alt in alts:
            branch = _resolve_ref(schema, alt)
            if branch is not None and _branch_allows(branch, value):
                return True
    return False


def _schema_typed(nodes: list[dict[str, Any]]) -> bool:
    """Whether the schema says anything about the value at these nodes: at
    least one is a real node (not the open or gated sentinel) carrying a
    type, alternatives, a const or an enum."""
    return any(
        node is not _OPEN
        and node is not _GATED
        and any(k in node for k in ("type", "anyOf", "oneOf", "const", "enum"))
        for node in nodes
    )


def _schema_type_names(schema: dict[str, Any], nodes: list[dict[str, Any]]) -> str:
    """The type names the nodes admit, for a message; `typed` when none is named."""
    names: list[str] = []
    for node in nodes:
        if node is _OPEN or node is _GATED:
            continue
        for branch in _branches(schema, node):
            if "const" in branch:
                names.append(f"const {branch['const']!r}")
            elif "enum" in branch:
                names.append(f"one of {branch['enum']!r}")
            types = branch.get("type")
            names.extend(
                str(name)
                for name in (types if isinstance(types, list) else [types])
                if name is not None
            )
    return " | ".join(dict.fromkeys(names)) or "typed"


def _is_consumer_path(rel: str) -> bool:
    """Whether a workdir-relative path is one the dead-key grep reads: the
    Snakefile, and .py/.smk files under scripts/ or rules/."""
    if rel == "Snakefile":
        return True
    top = rel.split("/", 1)[0]
    return top in ("scripts", "rules") and (
        rel.endswith((".py", ".smk")) or rel.rsplit("/", 1)[-1] == "Snakefile"
    )


def _grep_consumers(
    model_root: Path,
    token: str,
    consumers: Mapping[str, str] | None = None,
    cap: int = _GREP_CAP,
) -> list[str]:
    """Model-relative paths of files that read `token` (word-boundary), the
    dead-key oracle -- the worst silent failure is a config key nothing
    reads. The staged `consumers` texts are scanned beside the checkout's
    files, so a key only a staged rule reads is live.

    Ported from zygon's common.grep_consumers. Pure Python file reads, no
    shelling out and no glob-as-subprocess.
    """
    # Lookarounds, not \b: a key ending in a non-word character (`heat500+`)
    # has no word boundary before the quote that follows it.
    pattern = re.compile(r"(?<!\w)" + re.escape(token) + r"(?!\w)")
    hits: list[str] = []
    for rel, text in sorted((consumers or {}).items()):
        if not _is_consumer_path(rel):
            continue
        if pattern.search(text):
            hits.append(rel)
            if len(hits) >= cap:
                return hits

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

    for f in files:
        rel = str(f.relative_to(model_root))
        try:
            text = f.read_text(errors="ignore")
        except OSError:
            continue
        if pattern.search(text):
            hits.append(rel)
            if len(hits) >= cap:
                break
    return hits


class _Model:
    """The model checkout's default config (payload layers merged over it) and
    schema, loaded once, plus the staged consumer texts the dead-key grep
    scans beside the checkout."""

    def __init__(
        self,
        model_root: Path,
        layout: ConfigLayout,
        verdict: Verdict,
        layers: Sequence[Mapping[str, Any]] | None,
        consumers: Mapping[str, str] | None,
        *,
        profiled: bool,
    ) -> None:
        self.root = model_root
        self.consumers: Mapping[str, str] = consumers or {}
        self.default_cfg = _load_default_config(
            model_root, layout, verdict, layers or [], profiled=profiled
        )
        self.schema = _load_default_schema(model_root, layout, verdict)

    def check_key(self, addr: str, key: str, value: Any, verdict: Verdict) -> None:
        """The key exists and its value fits.

        The schema decides existence, except that under named properties
        beside `additionalProperties: true` the default config decides too.
        Without a schema the default config decides. A key the default lacks
        gets no type check.
        """
        self._check_existence(addr, key, value, verdict)

        if self.root.is_dir() or self.consumers:
            leaf = key.rsplit(".", maxsplit=1)[-1] if key else ""
            hits = _grep_consumers(self.root, leaf, self.consumers) if leaf else []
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

    def _check_existence(
        self, addr: str, key: str, value: Any, verdict: Verdict
    ) -> None:
        default = (
            _MISSING if self.default_cfg is None else _deep_get(self.default_cfg, key)
        )
        nodes: list[dict[str, Any]] = []
        if self.schema is not None:
            nodes = _schema_nodes(self.schema, key, self.default_cfg)
            if not nodes:
                verdict.fail(
                    "key-not-in-schema",
                    f"{addr}: '{key}' is not in the model's config schema -- "
                    "never introduce a new key",
                )
                return
            verdict.ok("key-exists", f"{addr}: '{key}' found in the config schema")
        elif self.default_cfg is not None:
            if default is _MISSING:
                verdict.fail(
                    "key-not-in-schema",
                    f"{addr}: '{key}' does not exist in the model's default "
                    "config -- never introduce a new key",
                )
                return
            verdict.ok("key-exists", f"{addr}: '{key}' found (default: {default!r})")

        if default is _MISSING:
            # No default to compare against: the schema's own type is the
            # only check left, and a typed node runs it (a `"+10%"` string
            # under `costs.overwrites`, which pypsa-eur types `number`).
            if (
                self.schema is not None
                and _schema_typed(nodes)
                and not _schema_allows(self.schema, nodes, value)
            ):
                verdict.fail(
                    "type-mismatch",
                    f"{addr}: '{key}' has no default; the config schema types "
                    f"it {_schema_type_names(self.schema, nodes)} but the new "
                    f"value {value!r} is {type(value).__name__}",
                )
            return
        if not type_compatible(default, value) and not (
            self.schema is not None and _schema_allows(self.schema, nodes, value)
        ):
            verdict.fail(
                "type-mismatch",
                f"{addr}: '{key}' default is {type(default).__name__} but "
                f"new value {value!r} is {type(value).__name__}",
            )


def _check_citation(
    addr: str,
    change: ConfigChange,
    bundle: Bundle,
    knowledge_model: Model | None,
    knowledge_root: Path | None,
    workflow_sha: str | None,
    verdict: Verdict,
) -> None:
    key = change.payload.key
    jb = change.justified_by
    if jb.book == SPECS_BOOK:
        verdict.ok("frame-citation", f"{addr}: '{key}' cites specs key '{jb.card}'")
        return

    if knowledge_model is None:
        verdict.skip("citation-skip", f"{addr}: {_NO_KNOWLEDGE}")
        return
    if not knowledge_available(knowledge_root):
        verdict.skip(
            "citation-skip",
            f"{addr}: citation not checked -- knowledge base unavailable",
        )
        return
    root = cast("Path", knowledge_root)

    if jb.book == METHODS_BOOK:
        if jb.card not in bundle.methods:
            verdict.fail(
                "method-not-declared",
                f"{addr}: cites method '{jb.card}' which the bundle's methods "
                "list does not name",
            )
        section = resolve_method_section(
            addr, jb, knowledge_model, root, verdict, workflow_sha
        )
        if section is not None:
            verdict.ok("citation", f"{addr}: methods/{jb.card} resolves")
        return

    section = resolve_carrier_section(
        addr, jb, knowledge_model, root, verdict, workflow_sha
    )
    if section is None:
        return
    levers = section.get("levers") or []
    lk = lever_covers(levers, key)
    if lk:
        verdict.ok("lever-match", f"{addr}: '{key}' covered by carrier lever '{lk}'")
    else:
        verdict.warn(
            "not-in-levers",
            f"{addr}: '{key}' not among the cited carrier card's levers -- either "
            "the card is incomplete or the citation is loose",
        )


def bundle_config_changes(bundle: Bundle) -> list[tuple[str, ConfigChange]]:
    """Every config change the bundle itself would apply: the common fold
    plus every effective scenario's fold, in that order."""
    changes = [(a, c) for a, c in fold(bundle) if isinstance(c, ConfigChange)]
    iteration_id = scenario_iteration_id(bundle)
    for scenario in effective_scenarios(bundle):
        changes.extend(fold_scenario(iteration_id, scenario))
    return changes


def check_config_static(
    bundle: Bundle,
    model_root: Path,
    knowledge_root: Path | None,
    *,
    workflow_sha: str | None = None,
    layers: Sequence[Mapping[str, Any]] | None = None,
    consumers: Mapping[str, str] | None = None,
    profile: WorkflowProfile | None = None,
) -> Verdict:
    """Validate the folded bundle's config surface. Pure: bundle, roots, the
    staged submission (config `layers`, `consumers` texts) and the workflow's
    profile in, verdict out."""
    verdict = Verdict(checker="config-static")
    config_changes = bundle_config_changes(bundle)
    knowledge_model = profile.knowledge_model if profile else None

    method_changes: list[tuple[str, ConfigChange]] = []
    if bundle.methods:
        if knowledge_model is None:
            verdict.skip(
                "methods-skip",
                "method entries not checked -- no knowledge base covers this workflow",
            )
        elif knowledge_available(knowledge_root):
            method_changes, method_verdict = method_config_changes(
                bundle, cast("Path", knowledge_root), workflow_sha
            )
            verdict.merge(method_verdict)
        else:
            verdict.skip(
                "methods-skip",
                "method entries not checked -- knowledge base unavailable",
            )

    if not config_changes and not method_changes:
        verdict.skip("no-config-changes", "nothing of kind 'config' in scope")
        return verdict

    layout = profile.config if profile else GENERIC_CONFIG
    model = _Model(
        model_root, layout, verdict, layers, consumers, profiled=profile is not None
    )

    bundle_keys = {change.payload.key for _addr, change in config_changes}
    for addr, change in method_changes:
        if change.payload.key in bundle_keys:
            verdict.warn(
                "method-key-overridden",
                f"{addr}: '{change.payload.key}' is also set by the bundle, which wins",
            )
        model.check_key(addr, change.payload.key, change.payload.value, verdict)

    for addr, change in config_changes:
        model.check_key(addr, change.payload.key, change.payload.value, verdict)
        _check_citation(
            addr, change, bundle, knowledge_model, knowledge_root, workflow_sha, verdict
        )

    verdict.merge(
        check_config_semantics(
            bundle.model, config_changes, model.default_cfg, model_root=model_root
        )
    )
    return verdict
