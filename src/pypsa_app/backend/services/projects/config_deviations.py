"""Semantic config diff. Which knobs a config changes vs the workflow default.

Deep-merge the chosen config over the workflow's stock default, matching
snakemake's update_config (non-dict values, lists included, replaced wholesale),
then emit only the leaves where the merged tree deviates from the default.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.errors import DomainError, NotFoundError
from pypsa_app.backend.kernel.workdir import has_workflow
from pypsa_app.backend.schemas.run import ConfigDeviation, ConfigDeviationsResponse
from pypsa_app.backend.services.projects.git import show_file
from pypsa_app.backend.workflows.profile import GENERIC_CONFIG, resolve_workflow

if TYPE_CHECKING:
    from pypsa_app.backend.models import Run

# Distinguishes a key absent from the default from one explicitly set to None.
_ABSENT = object()


class ConfigParseError(DomainError):
    """A config's YAML could not be parsed, or is not a mapping at the top level."""

    status_code = 422


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override into base without mutating either.

    Two dicts at the same key merge recursively. Anything else, lists included,
    is replaced wholesale, matching snakemake's update_config.
    """
    result = copy.deepcopy(base)
    for key, value in override.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            result[key] = deep_merge(current, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def compute_deviations(default_yaml: str, user_yaml: str) -> list[ConfigDeviation]:
    """Leaves where user-over-default deviates from the stock default.

    Both sides are parsed, deep-merged, then walked in parallel. Every leaf
    whose merged value differs from the default emits one dotted-path deviation,
    with default=None when the key is absent from the stock config. Raises
    ConfigParseError on unparsable or non-mapping YAML.
    """
    default = _parse_mapping(default_yaml)
    user = _parse_mapping(user_yaml)
    merged = deep_merge(default, user)
    deviations: list[ConfigDeviation] = []
    _walk(merged, default, [], deviations)
    return deviations


def _parse_mapping(text: str) -> dict[str, Any]:
    """Parse a YAML mapping, empty text as an empty mapping."""
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        msg = f"invalid YAML: {exc}"
        raise ConfigParseError(msg) from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        msg = "config must be a YAML mapping"
        raise ConfigParseError(msg)
    return parsed


def _walk(
    merged: dict[str, Any],
    default: object,
    prefix: list[str],
    out: list[ConfigDeviation],
) -> None:
    """Collect deviating leaves of merged against default under prefix."""
    default_map = default if isinstance(default, dict) else {}
    for key, value in merged.items():
        path = [*prefix, key]
        default_value = default_map.get(key, _ABSENT)
        dotted = ".".join(path)
        if isinstance(value, dict):
            _walk(value, default_value, path, out)
        elif default_value is _ABSENT:
            out.append(ConfigDeviation(path=dotted, default=None, current=value))
        elif value != default_value:
            out.append(
                ConfigDeviation(path=dotted, default=default_value, current=value)
            )


def run_config_snapshot(run: Run) -> str:
    """The config file snapshot captured when the run was created, or a 404."""
    if run.config_snapshot is None:
        msg = "No config snapshot for this run"
        raise NotFoundError(msg)
    return run.config_snapshot


def run_config_deviations(run: Run) -> ConfigDeviationsResponse:
    """How the run's frozen config deviates from the workflow's stock default.

    The default side is read from the project's pinned commit.
    """
    snapshot = run_config_snapshot(run)
    pin = run.project.workflow_sha
    if pin is None or not has_workflow(run.project):
        msg = "Project has no workflow"
        raise NotFoundError(msg)
    profile = resolve_workflow(run.project.workflow_url).profile
    candidates = (profile.config if profile else GENERIC_CONFIG).defaults
    found = (
        (path, text)
        for path in candidates
        if (text := show_file(run.project, pin, path)) is not None
    )
    default_path, default_yaml = next(found, (None, None))
    if default_path is None or default_yaml is None:
        msg = "Default config is absent at the pinned commit"
        raise NotFoundError(msg)
    return ConfigDeviationsResponse(
        base_sha=pin,
        configfile=run.configfile or "",
        default_config_path=default_path,
        deviations=compute_deviations(default_yaml, snapshot),
    )
