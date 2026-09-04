"""Baseline execution profiles: what a baseline run and its plot cards need
to invoke a model the same way its Snakefile does.

Ported from zygon's `referee/workspace.py` (`load_profile`, `deep_merge`,
`effective_config`, `render_templates`, `_render_one`, `render_targets`) as a
pure function seam over an explicit knowledge root and workdir. Zygon's
snakemake-binary resolution and per-model env knobs are not ported: this app
always invokes the standard toolchain, never a machine-local override.

A model's profile lives at `fixtures/recipes/baseline-<model>/manifest.yaml`
under the knowledge root, alongside its `config[.<variant>].yaml` overlays,
the reference GB config plus per-country variants.
"""

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from pypsa_app.backend.referee.bundle import Invocation, ModelName

VARIANT_RE = re.compile(r"^config(\.[a-z0-9]+)?\.yaml$")
DEFAULT_VARIANT = "config.yaml"

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_MISSING = object()


class ProfileError(Exception):
    """A baseline profile could not be loaded or rendered."""


class BaselineProfile(BaseModel):
    """One model's baseline execution profile."""

    model: ModelName
    targets: list[str]
    verify: dict[str, str]


def _recipe_dir(knowledge_root: Path, model: ModelName) -> Path:
    return knowledge_root / "fixtures" / "recipes" / f"baseline-{model}"


def load_profile(knowledge_root: Path, model: ModelName) -> BaselineProfile:
    """The model's baseline profile, read from the knowledge base's manifest."""
    path = _recipe_dir(knowledge_root, model) / "manifest.yaml"
    if not path.is_file():
        msg = f"knowledge base has no baseline profile for {model}"
        raise ProfileError(msg)
    manifest = yaml.safe_load(path.read_text()) or {}
    invocation = manifest.get("invocation") or {}
    verify = {
        entry["stage"]: entry["path"]
        for entry in (manifest.get("verify") or {}).get("networks") or []
        if entry.get("stage") and entry.get("path")
    }
    return BaselineProfile(
        model=model,
        targets=list(invocation.get("targets") or []),
        verify=verify,
    )


def list_variants(knowledge_root: Path, model: ModelName) -> list[str]:
    """The model's config variant file names, `DEFAULT_VARIANT` first, rest sorted."""
    recipe_dir = _recipe_dir(knowledge_root, model)
    if not recipe_dir.is_dir():
        msg = f"knowledge base has no baseline profile for {model}"
        raise ProfileError(msg)
    names = [
        p.name for p in recipe_dir.glob("config*.yaml") if VARIANT_RE.match(p.name)
    ]
    rest = sorted(name for name in names if name != DEFAULT_VARIANT)
    return ([DEFAULT_VARIANT] if DEFAULT_VARIANT in names else []) + rest


def read_variant(knowledge_root: Path, model: ModelName, variant: str) -> str:
    """The raw YAML text of one config variant."""
    if not VARIANT_RE.match(variant):
        msg = f"'{variant}' is not a valid baseline config variant name"
        raise ProfileError(msg)
    path = _recipe_dir(knowledge_root, model) / variant
    if not path.is_file():
        msg = f"no such baseline config variant: {variant}"
        raise ProfileError(msg)
    return path.read_text()


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Recursive dict merge, overlay wins. Lists and scalars replace outright."""
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def effective_config(workdir: Path, overlay_text: str) -> dict[str, Any]:
    """The config a workflow run in `workdir` will actually see, layered the
    way snakemake layers it: `config.default.yaml` (fallback root-level),
    then the installed `config.yaml` (fallback root-level) when present,
    then the overlay.
    """
    cfg: dict[str, Any] = {}
    for candidate in (
        workdir / "config" / "config.default.yaml",
        workdir / "config.default.yaml",
    ):
        if candidate.is_file():
            cfg = yaml.safe_load(candidate.read_text()) or {}
            break
    installed = next(
        (
            p
            for p in (workdir / "config" / "config.yaml", workdir / "config.yaml")
            if p.is_file()
        ),
        None,
    )
    if installed is not None:
        cfg = deep_merge(cfg, yaml.safe_load(installed.read_text()) or {})
    return deep_merge(cfg, yaml.safe_load(overlay_text) or {})


def _deep_get(cfg: Mapping[str, Any], dotted: str) -> Any:
    node: Any = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def render_templates(templates: Sequence[str], cfg: Mapping[str, Any]) -> list[str]:
    """Expand `{dotted.key}` placeholders against `cfg`.

    A single-element list collapses to its element, a multi-element list fans
    out one rendered path per element, cross-producting when several
    placeholders in one template are lists. Order is template order, then
    list order per placeholder. A missing key raises `ProfileError` naming it.
    """
    out: list[str] = []
    for template in templates:
        out.extend(_render_one(template, cfg))
    return out


def _render_one(template: str, cfg: Mapping[str, Any]) -> list[str]:
    match = _PLACEHOLDER.search(template)
    if not match:
        return [template]
    key = match.group(1)
    value = _deep_get(cfg, key)
    if value is _MISSING:
        msg = f"target template key '{key}' absent from the effective config"
        raise ProfileError(msg)
    values = value if isinstance(value, list) else [value]
    if not values:
        msg = f"target template key '{key}' is an empty list"
        raise ProfileError(msg)
    rendered: list[str] = []
    for v in values:
        piece = template[: match.start()] + str(v) + template[match.end() :]
        rendered.extend(_render_one(piece, cfg))
    return rendered


def deep_set(mapping: dict[str, Any], dotted_key: str, value: Any) -> None:
    """Set a dotted path into `mapping`, creating nested dicts as needed.

    A non-dict intermediate is replaced outright, the same as zygon's
    `common.deep_set`: a folded config change always wins over whatever
    shape was there before.
    """
    parts = dotted_key.split(".")
    node = mapping
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


_VERIFY_STAGE_ORDER: tuple[str, ...] = ("prepared", "solved")


def run_targets(profile: BaselineProfile, invocation: Invocation | None) -> list[str]:
    """Target templates: the profile's own, or the invocation's when it
    overrides them. `targets` replaces the profile's list outright,
    `extra_targets` extends it -- the default whenever the baseline heads
    stay buildable.
    """
    if invocation is not None and invocation.targets is not None:
        return list(invocation.targets)
    extra = list(invocation.extra_targets) if invocation is not None else []
    return list(profile.targets) + extra


def verify_pairs(
    profile: BaselineProfile, invocation: Invocation | None
) -> list[tuple[str, str]]:
    """(stage, template) pairs: the profile's verify networks in
    `("prepared", "solved")` order, replaced wholesale by the invocation's
    `replace_verify_networks` when set, then extended by its
    `verify_networks`. `collected` entries pass through untouched -- they
    are recorded, never asserted, by the post-run checkers.
    """
    base: list[tuple[str, str]]
    if invocation is not None and invocation.replace_verify_networks is not None:
        base = [(vn.stage, vn.path) for vn in invocation.replace_verify_networks]
    else:
        base = [
            (stage, profile.verify[stage])
            for stage in _VERIFY_STAGE_ORDER
            if stage in profile.verify
        ]
    extra = (
        [(vn.stage, vn.path) for vn in invocation.verify_networks]
        if invocation is not None
        else []
    )
    return base + extra


def solved_network_path(profile: BaselineProfile, cfg: Mapping[str, Any]) -> str:
    """The one path the profile's solved-network verify entry renders to."""
    template = profile.verify.get("solved")
    if template is None:
        msg = f"baseline profile for {profile.model} names no solved network"
        raise ProfileError(msg)
    rendered = render_templates([template], cfg)
    if len(rendered) != 1:
        msg = "solved network path is not unique for this config"
        raise ProfileError(msg)
    return rendered[0]
