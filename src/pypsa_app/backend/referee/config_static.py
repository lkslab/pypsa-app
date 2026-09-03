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
agent.knowledge, the one shared citation resolver. The cited recipe's
`levers` must cover the changed key (WARN only -- a recipe key may record a
parent path) and the cited rung must sit on the recipe's `boundary` ladder
for this model (FAIL if the ladder omits it, WARN if the recipe carries no
ladder at all). method_payload changes are citation-checked the same way
through load_method. Their payload materialization and patch application
(zygon shells out to `patch`) are deferred to phase 4, so each emits a SKIP
finding naming that.

Ported from zygon's referee/check_config.py and referee/common.py
(type_compatible, grep_consumers, lever_covers, the boundary-ladder half of
citation_check, find_recipe, fold). Not ported: the kind-rung matrix half of
citation_check (already enforced bundle-wide in bundle.py's
kind-rung-mismatch check), payload_patched_config and
grep_payload_consumers (method payload materialization, deferred),
check_anchor_drift (submodule SHA check, out of scope for a pure function
over explicit roots), and the CLI/--json surface.
"""

import re
from pathlib import Path
from typing import Any, cast, get_args

import yaml

from agent.knowledge import (
    KnowledgeError,
    Model,
    RecipeBook,
    load_method,
    load_recipe,
    model_section,
)
from pypsa_app.backend.referee.bundle import (
    Bundle,
    Change,
    ConfigChange,
    Justification,
    MethodPayloadChange,
)
from pypsa_app.backend.referee.verdict import Verdict

_RECIPE_BOOKS: tuple[RecipeBook, ...] = get_args(RecipeBook)
_METHODS_BOOK = "methods"
_GREP_CAP = 25
_MISSING = object()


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
    """Which of a recipe section's levers covers `key`, or None.

    A cover is an exact match or a prefix relation in either direction (a
    lever may record a parent path). Ported verbatim from zygon's
    common.lever_covers, over the real recipe schema's `levers` list of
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


def _load_default_config(model_root: Path, verdict: Verdict) -> dict[str, Any] | None:
    """The model's default config: config/ for eur, the repo root for earth.

    Ported from zygon's common.load_model_config, over an explicit root
    instead of a bundle-derived one.
    """
    for rel in ("config/config.default.yaml", "config.default.yaml"):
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
    verdict.warn(
        "config-default-missing",
        "no config.default.yaml in the model checkout -- is it checked out?",
    )
    return None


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


def _knowledge_available(knowledge_root: Path | None) -> bool:
    """A fetched checkout, distinguishable from `None` or a not-yet-fetched
    root without shelling out to git ourselves."""
    return knowledge_root is not None and (knowledge_root / "cookbooks").is_dir()


def _resolve_recipe_section(
    addr: str,
    jb: Justification,
    model: Model,
    knowledge_root: Path,
    verdict: Verdict,
) -> dict[str, Any] | None:
    """find_recipe, a thin wrapper over load_recipe + model_section, plus the
    boundary-ladder half of zygon's citation_check (the kind-rung matrix half
    is already enforced bundle-wide by bundle.py's kind-rung-mismatch check).
    """
    if jb.book not in _RECIPE_BOOKS:
        verdict.fail(
            "book-not-citable",
            f"{addr}: book {jb.book!r} is not a recipe book (citable: "
            f"{list(_RECIPE_BOOKS)}) -- cite a card-named recipe",
        )
        return None
    try:
        recipe = load_recipe(knowledge_root, model, jb.book, jb.recipe)
        section = model_section(recipe, model)
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None

    ladder = {entry.get("rung") for entry in section.get("boundary") or []}
    if not ladder:
        verdict.warn(
            "ladder-missing",
            f"{addr}: recipe '{jb.recipe}' carries no boundary ladder for "
            f"{model} -- rung {jb.rung} is unverifiable",
        )
    elif jb.rung not in ladder:
        verdict.fail(
            "rung-not-on-ladder",
            f"{addr}: cites {jb.rung} but the recipe's boundary ladder for "
            f"{model} only has {sorted(r for r in ladder if r)}",
        )
    return section


def _resolve_method_section(
    addr: str,
    jb: Justification,
    model: Model,
    knowledge_root: Path,
    verdict: Verdict,
) -> dict[str, Any] | None:
    """A method_payload's citation, resolved via load_method + model_section."""
    if jb.book != _METHODS_BOOK:
        verdict.fail(
            "book-not-citable",
            f"{addr}: a method_payload change must cite the "
            f"{_METHODS_BOOK!r} book, got {jb.book!r}",
        )
        return None
    try:
        method = load_method(knowledge_root, model, jb.recipe)
        return model_section(method, model)
    except KnowledgeError as e:
        verdict.fail("citation-unresolvable", f"{addr}: {e}")
        return None


def _fold(bundle: Bundle) -> list[tuple[str, Change]]:
    """Effective (address, change) pairs: config changes last-write-wins per
    key, everything else dropped when a later change supersedes it.

    Ported from zygon's common.fold, scoped to what this checker needs --
    superseded code/rule/data changes are dropped but never separately
    checked here.
    """
    superseded: set[str] = set()
    flat: list[tuple[str, Change]] = []
    for iteration in bundle.iterations:
        for idx, change in enumerate(iteration.changes):
            addr = f"{iteration.id}/{idx}"
            if change.supersedes is not None:
                superseded.add(change.supersedes)
            flat.append((addr, change))

    effective: list[tuple[str, Change]] = []
    config_last: dict[str, tuple[str, Change]] = {}
    for addr, change in flat:
        if addr in superseded:
            continue
        if isinstance(change, ConfigChange):
            config_last[change.payload.key] = (addr, change)
        else:
            effective.append((addr, change))
    effective.extend(config_last.values())
    return effective


def _check_config_change(
    addr: str,
    change: ConfigChange,
    default_cfg: dict[str, Any] | None,
    model_root: Path,
    model: Model,
    knowledge_root: Path | None,
    verdict: Verdict,
) -> None:
    key = change.payload.key
    value = change.payload.value

    if default_cfg is not None:
        default = _deep_get(default_cfg, key)
        if default is _MISSING:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' does not exist in the model's default "
                "config -- never introduce a new key",
            )
        else:
            verdict.ok("key-exists", f"{addr}: '{key}' found (default: {default!r})")
            if not type_compatible(default, value):
                verdict.fail(
                    "type-mismatch",
                    f"{addr}: '{key}' default is {type(default).__name__} but "
                    f"new value {value!r} is {type(value).__name__}",
                )

    if model_root.is_dir():
        leaf = key.split(".")[-1] if key else ""
        hits = _grep_consumers(model_root, leaf) if leaf else []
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

    if not _knowledge_available(knowledge_root):
        verdict.skip(
            "citation-skip",
            f"{addr}: citation not checked -- knowledge base unavailable",
        )
        return

    section = _resolve_recipe_section(
        addr, change.justified_by, model, cast("Path", knowledge_root), verdict
    )
    if section is None:
        return
    levers = section.get("levers") or []
    lk = lever_covers(levers, key)
    if lk:
        verdict.ok("lever-match", f"{addr}: '{key}' covered by recipe lever '{lk}'")
    else:
        verdict.warn(
            "not-in-levers",
            f"{addr}: '{key}' not among the cited recipe's levers -- either "
            "the recipe is incomplete or the citation is loose",
        )


def _check_method_payload_change(
    addr: str,
    change: MethodPayloadChange,
    model: Model,
    knowledge_root: Path | None,
    verdict: Verdict,
) -> None:
    if change.payload.method != change.justified_by.recipe:
        verdict.fail(
            "payload-method-mismatch",
            f"{addr}: method_payload materializes '{change.payload.method}' but "
            f"cites '{change.justified_by.recipe}' -- they must be the same spec",
        )

    if not _knowledge_available(knowledge_root):
        verdict.skip(
            "citation-skip",
            f"{addr}: citation not checked -- knowledge base unavailable",
        )
        return

    section = _resolve_method_section(
        addr, change.justified_by, model, cast("Path", knowledge_root), verdict
    )
    if section is not None:
        verdict.ok("citation", f"{addr}: methods/{change.justified_by.recipe} resolves")
    verdict.skip(
        "payload-deferred",
        f"{addr}: payload materialization and patch application for "
        f"'{change.payload.method}' are deferred to phase 4",
    )


def check_config_static(
    bundle: Bundle, model_root: Path, knowledge_root: Path | None
) -> Verdict:
    """Validate the folded bundle's config surface. Pure: bundle + roots in,
    verdict out."""
    verdict = Verdict(checker="config-static")
    changes = _fold(bundle)
    config_changes = [(a, c) for a, c in changes if isinstance(c, ConfigChange)]
    method_changes = [(a, c) for a, c in changes if isinstance(c, MethodPayloadChange)]

    if not config_changes and not method_changes:
        verdict.skip(
            "no-config-changes", "nothing of kind 'config' or 'method_payload' in scope"
        )
        return verdict

    default_cfg = _load_default_config(model_root, verdict) if config_changes else None

    for addr, change in config_changes:
        _check_config_change(
            addr, change, default_cfg, model_root, bundle.model, knowledge_root, verdict
        )

    for addr, method_change in method_changes:
        _check_method_payload_change(
            addr, method_change, bundle.model, knowledge_root, verdict
        )

    return verdict
