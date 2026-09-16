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
own entries are folded in. The `tracker` book is a study-frame citation,
checked against the tracker by referee.frame, not here.

The config surface is the checkout plus the `overlay`: the staged files a
submission stitches onto the checkout (method payloads, the bundle's own
code, rule and data changes), as a mapping of workdir-relative path to
text. A payload that patches `config/config.default.yaml` or ships a rule
introduces keys and consumers the checkout alone does not have, so the
overlay is read first and shadows the file on disk (zygon's
payload_patched_config and grep_payload_consumers, over text the caller
already staged instead of a temp copy and a subprocess).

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
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import yaml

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
    TRACKER_BOOK,
    knowledge_available,
    resolve_carrier_section,
    resolve_method_section,
)
from pypsa_app.backend.referee.methods import method_config_changes
from pypsa_app.backend.referee.verdict import Verdict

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


_DEFAULT_CONFIG_PATHS = ("config/config.default.yaml", "config.default.yaml")


def _load_default_config(
    model_root: Path, verdict: Verdict, overlay: Mapping[str, str]
) -> dict[str, Any] | None:
    """The model's default config: config/ for eur, the repo root for earth,
    the overlay's text ahead of the file on disk.

    Ported from zygon's common.load_model_config, over an explicit root
    instead of a bundle-derived one.
    """
    for rel in _DEFAULT_CONFIG_PATHS:
        text = overlay.get(rel)
        if text is None:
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
        return doc
    verdict.warn(
        "config-default-missing",
        "no config.default.yaml in the model checkout -- is it checked out?",
    )
    return None


def _load_default_schema(model_root: Path) -> dict[str, Any] | None:
    """The model's JSON schema for its config, when it ships one. Best
    effort: an absent or unreadable schema only loses the anyOf leniency."""
    candidate = model_root / "config" / "schema.default.json"
    if not candidate.is_file():
        return None
    try:
        doc = json.loads(candidate.read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _schema_node(schema: dict[str, Any], dotted: str) -> dict[str, Any] | None:
    """The schema node for a dotted key, walking `properties` (and
    `additionalProperties` for map-shaped blocks such as per-year caps)."""
    node: Any = schema
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return None
        props = node.get("properties")
        if isinstance(props, dict) and part in props:
            node = props[part]
            continue
        extra = node.get("additionalProperties")
        if isinstance(extra, dict):
            node = extra
            continue
        return None
    return node if isinstance(node, dict) else None


def _schema_allows(node: dict[str, Any], value: Any) -> bool:
    """Whether some branch of the node's anyOf/oneOf names `value`'s JSON
    type. Only the branch alternatives are consulted: a key whose default is
    `false` but whose schema also admits a string (`averaging: 24h`) passes
    here where `type_compatible` cannot know."""
    branches = node.get("anyOf") or node.get("oneOf") or []
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        if "const" in branch and branch["const"] == value:
            return True
        types = branch.get("type")
        names = types if isinstance(types, list) else [types]
        for name in names:
            accepted = _JSON_TYPES.get(str(name), ())
            if isinstance(value, bool):
                if bool in accepted:
                    return True
            elif accepted and isinstance(value, accepted) and bool not in accepted:
                return True
    return False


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
    overlay: Mapping[str, str] | None = None,
    cap: int = _GREP_CAP,
) -> list[str]:
    """Model-relative paths of files that read `token` (word-boundary), the
    dead-key oracle -- the worst silent failure is a config key nothing
    reads. The overlay's texts are searched first and shadow the same paths
    on disk, so a key only a stitched rule reads is live.

    Ported from zygon's common.grep_consumers. Pure Python file reads, no
    shelling out and no glob-as-subprocess.
    """
    pattern = re.compile(r"\b" + re.escape(token) + r"\b")
    hits: list[str] = []
    shadowed: set[str] = set()
    for rel, text in sorted((overlay or {}).items()):
        if not _is_consumer_path(rel):
            continue
        shadowed.add(rel)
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
        if rel in shadowed:
            continue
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
    """The model checkout's default config and schema, loaded once, with the
    overlay's files shadowing the checkout's."""

    def __init__(
        self, model_root: Path, verdict: Verdict, overlay: Mapping[str, str] | None
    ) -> None:
        self.root = model_root
        self.overlay: Mapping[str, str] = overlay or {}
        self.default_cfg = _load_default_config(model_root, verdict, self.overlay)
        self.schema = _load_default_schema(model_root)

    def check_key(self, addr: str, key: str, value: Any, verdict: Verdict) -> None:
        if self.default_cfg is not None:
            default = _deep_get(self.default_cfg, key)
            if default is _MISSING:
                verdict.fail(
                    "key-not-in-schema",
                    f"{addr}: '{key}' does not exist in the model's default "
                    "config -- never introduce a new key",
                )
            else:
                verdict.ok(
                    "key-exists", f"{addr}: '{key}' found (default: {default!r})"
                )
                if not type_compatible(default, value) and not self._schema_ok(
                    key, value
                ):
                    verdict.fail(
                        "type-mismatch",
                        f"{addr}: '{key}' default is {type(default).__name__} but "
                        f"new value {value!r} is {type(value).__name__}",
                    )

        if self.root.is_dir() or self.overlay:
            leaf = key.rsplit(".", maxsplit=1)[-1] if key else ""
            hits = _grep_consumers(self.root, leaf, self.overlay) if leaf else []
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

    def _schema_ok(self, key: str, value: Any) -> bool:
        if self.schema is None:
            return False
        node = _schema_node(self.schema, key)
        return node is not None and _schema_allows(node, value)


def _check_citation(
    addr: str,
    change: ConfigChange,
    bundle: Bundle,
    knowledge_root: Path | None,
    workflow_sha: str | None,
    verdict: Verdict,
) -> None:
    key = change.payload.key
    jb = change.justified_by
    if jb.book == TRACKER_BOOK:
        verdict.ok("frame-citation", f"{addr}: '{key}' cites tracker key '{jb.card}'")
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
            addr, jb, bundle.model, root, verdict, workflow_sha
        )
        if section is not None:
            verdict.ok("citation", f"{addr}: methods/{jb.card} resolves")
        return

    section = resolve_carrier_section(
        addr, jb, bundle.model, root, verdict, workflow_sha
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
    overlay: Mapping[str, str] | None = None,
) -> Verdict:
    """Validate the folded bundle's config surface. Pure: bundle, roots and
    the staged overlay in, verdict out."""
    verdict = Verdict(checker="config-static")
    config_changes = bundle_config_changes(bundle)

    method_changes: list[tuple[str, ConfigChange]] = []
    if bundle.methods:
        if knowledge_available(knowledge_root):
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

    model = _Model(model_root, verdict, overlay)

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
        _check_citation(addr, change, bundle, knowledge_root, workflow_sha, verdict)

    return verdict
