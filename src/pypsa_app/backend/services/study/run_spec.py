"""A bundle run's spec: the base config with the changes folded on, the targets
and the verify networks.

Target and verify entries are `{dotted.key}` templates rendered against the
effective config (workdir files plus overlay). Without a profile the base
lists are empty, so only an invocation's own entries count.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.study import VerifyNetwork
from pypsa_app.backend.workflows.config import (
    MISSING,
    deep_get,
    deep_merge,
    deep_set,
    first_present,
)
from pypsa_app.backend.workflows.profile import GENERIC_CONFIG

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.study import Bundle, Invocation
    from pypsa_app.backend.workflows.profile import (
        ConfigLayout,
        VerifyStage,
        WorkflowProfile,
    )

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")


def effective_config(
    workdir: Path, overlay_text: str, layout: ConfigLayout
) -> dict[str, Any]:
    """The config a workflow run in `workdir` will actually see, layered the
    way snakemake layers it: the first present default, then the first
    present installed config, then the overlay.
    """
    cfg: dict[str, Any] = {}
    default = first_present(workdir, layout.defaults)
    if default is not None:
        cfg = yaml.safe_load((workdir / default).read_text()) or {}
    installed = first_present(workdir, layout.installed)
    if installed is not None:
        cfg = deep_merge(cfg, yaml.safe_load((workdir / installed).read_text()) or {})
    return deep_merge(cfg, yaml.safe_load(overlay_text) or {})


def _run_dir(cfg: Mapping[str, Any], keys: Sequence[str]) -> str:
    """Each non-empty value at `keys`, joined with a trailing `/`."""
    parts = (deep_get(cfg, key) for key in keys)
    return "".join(f"{part}/" for part in parts if part not in (MISSING, None, ""))


def render_templates(
    templates: Sequence[str],
    cfg: Mapping[str, Any],
    run_dir_keys: Sequence[str] = (),
) -> list[str]:
    """Expand `{dotted.key}` placeholders against `cfg`, plus the derived
    `{run_dir}` (see `_run_dir`) when `run_dir_keys` is non-empty.

    A single-element list collapses to its element, a multi-element list fans
    out one rendered path per element, cross-producting when several
    placeholders in one template are lists. Order is template order, then
    list order per placeholder. A missing key raises `UnprocessableError` naming it.
    """
    if run_dir_keys:
        cfg = {**cfg, "run_dir": _run_dir(cfg, run_dir_keys)}
    out: list[str] = []
    for template in templates:
        out.extend(_render_one(template, cfg))
    return out


def _render_one(template: str, cfg: Mapping[str, Any]) -> list[str]:
    match = _PLACEHOLDER.search(template)
    if not match:
        return [template]
    key = match.group(1)
    value = deep_get(cfg, key)
    if value is MISSING:
        msg = f"target template key '{key}' absent from the effective config"
        raise UnprocessableError(msg)
    values = value if isinstance(value, list) else [value]
    if not values:
        msg = f"target template key '{key}' is an empty list"
        raise UnprocessableError(msg)
    rendered: list[str] = []
    for v in values:
        piece = template[: match.start()] + str(v) + template[match.end() :]
        rendered.extend(_render_one(piece, cfg))
    return rendered


_VERIFY_STAGE_ORDER: tuple[VerifyStage, ...] = ("prepared", "solved")


def run_targets(
    profile: WorkflowProfile | None, invocation: Invocation | None
) -> list[str]:
    """Target templates, the invocation's when it overrides them, else the
    profile's own (none without a profile) extended by `extra_targets`.
    Extending is the default.
    """
    if invocation is not None and invocation.targets is not None:
        return list(invocation.targets)
    extra = list(invocation.extra_targets) if invocation is not None else []
    base = list(profile.run.targets) if profile is not None else []
    return base + extra


def verify_pairs(
    profile: WorkflowProfile | None, invocation: Invocation | None
) -> list[tuple[VerifyStage, str]]:
    """(stage, template) pairs to verify, the profile's verify networks in
    `("prepared", "solved")` order by default, replaced wholesale by the
    invocation's `replace_verify_networks` when set, then extended by its
    `verify_networks`. `collected` entries are recorded only, never
    asserted, by the post-run checkers.
    """
    base: list[tuple[VerifyStage, str]]
    if invocation is not None and invocation.replace_verify_networks is not None:
        base = [(vn.stage, vn.path) for vn in invocation.replace_verify_networks]
    else:
        verify = profile.run.verify if profile is not None else {}
        base = [
            (stage, verify[stage]) for stage in _VERIFY_STAGE_ORDER if stage in verify
        ]
    extra = (
        [(vn.stage, vn.path) for vn in invocation.verify_networks]
        if invocation is not None
        else []
    )
    return base + extra


@dataclass(frozen=True)
class RunSpec:
    """Everything a submission needs to dispatch, already rendered."""

    config_text: str
    targets: list[str]
    verify: list[VerifyNetwork]


def build_run_spec(
    workdir: Path, profile: WorkflowProfile | None, bundle: Bundle
) -> RunSpec:
    """The bundle's run spec: changes folded onto the profile's base config,
    targets and verify networks rendered against the effective config.

    Assumes the gate passed. An `UnprocessableError` here means a target or
    verify template names a key absent from the effective config.
    """
    overlay: dict[str, Any] = {}
    layout = GENERIC_CONFIG
    run_dir_keys: tuple[str, ...] = ()
    if profile is not None:
        overlay = deepcopy(profile.run.base_config)
        layout = profile.config
        run_dir_keys = profile.run.run_dir
    for change in bundle.changes:
        deep_set(overlay, change.key, change.value)
    config_text = yaml.safe_dump(overlay)

    cfg = effective_config(workdir, config_text, layout)
    targets = render_templates(
        run_targets(profile, bundle.invocation), cfg, run_dir_keys
    )
    verify = [
        VerifyNetwork(stage=stage, path=rendered)
        for stage, template in verify_pairs(profile, bundle.invocation)
        for rendered in render_templates([template], cfg, run_dir_keys)
    ]
    return RunSpec(config_text=config_text, targets=targets, verify=verify)


__all__ = [
    "RunSpec",
    "build_run_spec",
    "effective_config",
    "render_templates",
    "run_targets",
    "verify_pairs",
]
