"""Generic mechanics of a bundle run's targets, verify networks and config.

A workflow's profile names the snakemake targets a bundle run builds, the
networks the post-run checks verify, and the base config overlay every bundle
run starts from. Without a profile the base lists are empty, so only an
invocation's own entries count. Target and verify entries are `{dotted.key}`
templates rendered against the effective config, the config the workflow will
actually see once the workdir's own files and the overlay are layered.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.errors import DomainError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from pypsa_app.backend.referee.bundle import Invocation
    from pypsa_app.backend.workflows.profile import (
        ConfigLayout,
        VerifyStage,
        WorkflowProfile,
    )

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_MISSING = object()


class ProfileError(DomainError):
    """A target or verify template could not be rendered."""

    status_code = 422


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Recursive dict merge, overlay wins. Lists and scalars replace outright."""
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _first_present(workdir: Path, candidates: Sequence[str]) -> Path | None:
    return next((p for c in candidates if (p := workdir / c).is_file()), None)


def effective_config(
    workdir: Path, overlay_text: str, layout: ConfigLayout
) -> dict[str, Any]:
    """The config a workflow run in `workdir` will actually see, layered the
    way snakemake layers it: the first present default, then the first
    present installed config, then the overlay.
    """
    cfg: dict[str, Any] = {}
    default = _first_present(workdir, layout.defaults)
    if default is not None:
        cfg = yaml.safe_load(default.read_text()) or {}
    installed = _first_present(workdir, layout.installed)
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


def _run_dir(cfg: Mapping[str, Any], keys: Sequence[str]) -> str:
    """Each non-empty value at `keys`, joined with a trailing `/`."""
    parts = (_deep_get(cfg, key) for key in keys)
    return "".join(f"{part}/" for part in parts if part not in (_MISSING, None, ""))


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
    list order per placeholder. A missing key raises `ProfileError` naming it.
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


__all__ = [
    "ProfileError",
    "deep_merge",
    "deep_set",
    "effective_config",
    "render_templates",
    "run_targets",
    "verify_pairs",
]
