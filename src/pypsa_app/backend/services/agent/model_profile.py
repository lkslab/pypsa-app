"""Model execution profiles: what a bundle's run needs to invoke a model the
way its Snakefile does, and the config layering the fold reproduces.

A profile is app-owned: the target templates the run builds, the verify
templates the post-run checks read, and the one deployment overlay every
study starts from (the solver, a fact of this installation rather than of
any study, so no card or tracker key could honestly justify it). Templates
render against the effective config (`config.default.yaml` <- the workdir's
own `config.yaml` when present <- the study's overlay), so a study that
moves `run.name` or `planning_horizons` retargets correctly.

Ported from zygon's `referee/workspace.py` (`deep_merge`, `effective_config`,
`render_templates`, `_render_one`, `render_targets`) as pure functions over
an explicit workdir. Zygon's snakemake-binary resolution and per-model env
knobs are not ported: this app always invokes the standard toolchain.
"""

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.referee.bundle import Invocation, ModelName, VerifyStage

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_MISSING = object()


class ProfileError(DomainError):
    """A model profile could not be loaded or rendered."""

    status_code = 422


class ModelProfile(BaseModel):
    """One model's execution profile."""

    model: ModelName
    targets: list[str]
    verify: dict[VerifyStage, str]
    # Layer zero of every fold: deployment facts, never study decisions.
    base_config: dict[str, Any]
    # Snakemake flags every run of this model needs besides its targets.
    flags: list[str] = []


_EUR_COMPOSED = "resources/{run.name}/networks/composed_{planning_horizons}.nc"
_EUR_SOLVED = "results/{run.name}/networks/solved_{planning_horizons}.nc"

PROFILES: dict[ModelName, ModelProfile] = {
    "pypsa-eur": ModelProfile(
        model="pypsa-eur",
        # The network heads only, never `all`: the default target drags the
        # summary and plot tail into execution, and a cosmetic plot rule
        # failing would fail an otherwise good solve.
        targets=[_EUR_COMPOSED, _EUR_SOLVED],
        verify={"prepared": _EUR_COMPOSED, "solved": _EUR_SOLVED},
        # The default solver is gurobi, which needs a license this
        # deployment does not assume.
        base_config={
            "solving": {"solver": {"name": "highs", "options": "highs-default"}}
        },
        # Local execution refuses to start without a core count. One core
        # runs the jobs in sequence: pypsa-eur's build jobs are memory-heavy
        # and running them side by side exhausts a laptop. The checkout's
        # default workflow profile only selects a logger the app replaces
        # with its own, so it is switched off.
        flags=["--workflow-profile", "none", "--cores", "1"],
    ),
}


def load_profile(model: ModelName) -> ModelProfile:
    """The model's execution profile."""
    profile = PROFILES.get(model)
    if profile is None:
        msg = f"no execution profile for {model}"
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
    profile's own extended by `extra_targets`. Extending is the default,
    used as long as the profile's heads stay buildable.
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
