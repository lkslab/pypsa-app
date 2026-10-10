"""The app-owned execution profile a bundle run uses to invoke a model.

A profile names the snakemake targets a bundle run builds, the networks the
post-run checks verify, and the base config overlay every bundle run starts
from. Only pypsa-eur has one. Target and verify entries are `{dotted.key}`
templates rendered against the effective config, the config the workflow will
actually see once the workdir's own files and the overlay are layered.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel

from pypsa_app.backend.errors import DomainError

# Eager, not under TYPE_CHECKING: ModelProfile is a pydantic model that
# resolves its field annotations at class-definition time.
from pypsa_app.backend.referee.bundle import ModelName  # noqa: TC001
from pypsa_app.backend.workflows.profile import VerifyStage  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from pypsa_app.backend.referee.bundle import Invocation

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_MISSING = object()

COMPOSED = "resources/{run_dir}networks/composed_{planning_horizons}.nc"
SOLVED = "results/{run_dir}networks/solved_{planning_horizons}.nc"


def run_dir(run: Mapping[str, Any]) -> str:
    """The run directory segment pypsa-eur's `get_rdir` builds: the optional
    `prefix/` then the optional `name/`, so empty parts leave no empty segment.
    (A scenario-enabled run's `{run}` wildcard is not resolvable here, so its
    name stands in.)
    """
    name = run.get("name") or ""
    rdir = f"{name}/" if name else ""
    prefix = run.get("prefix") or ""
    return f"{prefix}/{rdir}" if prefix else rdir


class ProfileError(DomainError):
    """A model profile could not be found or rendered."""

    status_code = 422


class ModelProfile(BaseModel):
    """One model's execution profile."""

    model: ModelName
    targets: list[str]
    verify: dict[VerifyStage, str]
    base_config: dict[str, Any]


PROFILES: dict[ModelName, ModelProfile] = {
    "pypsa-eur": ModelProfile(
        model="pypsa-eur",
        targets=[COMPOSED, SOLVED],
        verify={"prepared": COMPOSED, "solved": SOLVED},
        base_config={
            "solving": {"solver": {"name": "highs", "options": "highs-default"}}
        },
    ),
}


def profile_for(model: ModelName) -> ModelProfile:
    """The model's profile, `ProfileError` for a model without one."""
    profile = PROFILES.get(model)
    if profile is None:
        msg = "Bundle runs support pypsa-eur only"
        raise ProfileError(msg)
    return profile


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
    """Expand `{dotted.key}` placeholders against `cfg`, plus the derived
    `{run_dir}` (see `run_dir`).

    A single-element list collapses to its element, a multi-element list fans
    out one rendered path per element, cross-producting when several
    placeholders in one template are lists. Order is template order, then
    list order per placeholder. A missing key raises `ProfileError` naming it.
    """
    run = cfg.get("run")
    cfg = {**cfg, "run_dir": run_dir(run if isinstance(run, dict) else {})}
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

    A non-dict intermediate is replaced outright, so a folded config change
    always wins over whatever shape was there before.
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


_VERIFY_STAGE_ORDER: tuple[VerifyStage, ...] = ("prepared", "solved")


def run_targets(profile: ModelProfile, invocation: Invocation | None) -> list[str]:
    """Target templates, the invocation's when it overrides them, else the
    profile's own extended by `extra_targets`. Extending is the default.
    """
    if invocation is not None and invocation.targets is not None:
        return list(invocation.targets)
    extra = list(invocation.extra_targets) if invocation is not None else []
    return list(profile.targets) + extra


def verify_pairs(
    profile: ModelProfile, invocation: Invocation | None
) -> list[tuple[str, str]]:
    """(stage, template) pairs to verify, the profile's verify networks in
    `("prepared", "solved")` order by default, replaced wholesale by the
    invocation's `replace_verify_networks` when set, then extended by its
    `verify_networks`. `collected` entries are recorded only, never
    asserted, by the post-run checkers.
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


__all__ = [
    "PROFILES",
    "ModelProfile",
    "ProfileError",
    "deep_merge",
    "deep_set",
    "effective_config",
    "profile_for",
    "render_templates",
    "run_dir",
    "run_targets",
    "verify_pairs",
]
