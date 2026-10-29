"""The config-static check: does a bundle's config surface exist, type-check, and
get read by the model?

Pure over what the caller loaded: the workflow's config schema, its default
config and a consumer index. Each change's dotted key must exist, the new value's
type must match the default's, and the key's leaf must have a live consumer
(grepped, never invented, so a dead key cannot let the run quietly ignore the
change). `grep_consumers` is the pure
file scan the caller builds the index from.
"""

import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pypsa_app.backend.schemas.study import ConfigChange, Verdict
from pypsa_app.backend.workflows.config import MISSING, deep_get

# A token to the model-relative files reading it.
ConsumerIndex = Callable[[str], list[str]]

_GREP_CAP = 25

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

    Bool is its own type (never numeric-compatible), plain numbers cross
    int/float, and a list value against a scalar default is checked
    element-wise.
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
        return _GATED if deep_get(default_cfg, dotted) is not MISSING else None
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


def schema_admits(
    schema: dict[str, Any], dotted: str, default_cfg: dict[str, Any] | None
) -> bool:
    """Whether the schema admits the dotted key, given the default config."""
    return bool(_schema_nodes(schema, dotted, default_cfg))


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


def grep_consumers(model_root: Path, token: str, cap: int = _GREP_CAP) -> list[str]:
    """Model-relative paths of files that read `token` (word-boundary)."""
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
    default = MISSING if default_cfg is None else deep_get(default_cfg, key)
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
        if default is MISSING:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' does not exist in the model's default "
                "config -- never introduce a new key",
            )
            return
        verdict.ok("key-exists", f"{addr}: '{key}' found (default: {default!r})")

    if default is MISSING:
        return
    if not type_compatible(default, value) and not (
        schema is not None and _schema_allows(schema, nodes, value)
    ):
        verdict.fail(
            "type-mismatch",
            f"{addr}: '{key}' default is {type(default).__name__} but "
            f"new value {value!r} is {type(value).__name__}",
        )


def check_config_static(
    changes: Sequence[ConfigChange],
    *,
    schema: dict[str, Any] | None,
    default_cfg: dict[str, Any] | None,
    consumers: ConsumerIndex | None,
) -> Verdict:
    """Validate the changes' config surface. Pure: changes and what the caller
    loaded in, verdict out. `consumers=None` means no model checkout."""
    verdict = Verdict(checker="config-static")
    for index, change in enumerate(changes):
        addr = f"changes/{index}"
        key = change.key
        _check_key(addr, key, change.value, default_cfg, schema, verdict)
        if consumers is None:
            verdict.warn(
                "no-model-checkout",
                f"{addr}: model checkout absent -- consumer check skipped",
            )
            continue
        leaf = key.split(".")[-1]
        hits = consumers(leaf)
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
    return verdict
