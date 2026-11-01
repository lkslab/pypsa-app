"""Which knobs a config changes against the workflow default, as a semantic diff."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.run import ConfigDeviation, ConfigDeviationsResponse
from pypsa_app.backend.services.runs.config_snapshot import read_config_snapshot
from pypsa_app.backend.workdir.git import show_file
from pypsa_app.backend.workdir.paths import has_workflow, project_dir
from pypsa_app.backend.workflows.config import deep_merge, first_present
from pypsa_app.backend.workflows.profile import GENERIC_CONFIG
from pypsa_app.backend.workflows.selection import profile_for_project_url

if TYPE_CHECKING:
    from pypsa_app.backend.models import Run

# Distinguishes a key absent from the default from one explicitly set to None.
_ABSENT = object()


def compute_deviations(default_yaml: str, user_yaml: str) -> list[ConfigDeviation]:
    """Leaves where user-over-default deviates from the stock default."""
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
        raise UnprocessableError(msg) from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        msg = "config must be a YAML mapping"
        raise UnprocessableError(msg)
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


def run_config_deviations(run: Run) -> ConfigDeviationsResponse:
    """How the run's frozen config deviates from the workflow's stock default."""
    snapshot = read_config_snapshot(run)
    pin = run.project.workflow_sha
    if pin is None or not has_workflow(run.project):
        msg = "Project has no workflow"
        raise NotFoundError(msg)
    profile = profile_for_project_url(run.project.workflow_url)
    candidates = (profile.config if profile else GENERIC_CONFIG).defaults
    default_path = first_present(project_dir(run.project), candidates)
    default_yaml = (
        show_file(run.project, pin, default_path) if default_path is not None else None
    )
    if default_path is None or default_yaml is None:
        msg = "Default config is absent from the checkout or at the pinned commit"
        raise NotFoundError(msg)
    return ConfigDeviationsResponse(
        base_sha=pin,
        configfile=run.configfile or "",
        default_config_path=default_path,
        deviations=compute_deviations(default_yaml, snapshot),
    )
