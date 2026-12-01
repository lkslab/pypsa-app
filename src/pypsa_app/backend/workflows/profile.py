"""Workflow profiles from the manifests of the registry, the only place a model id maps to a repo."""

import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from knowledge import (
    GENERIC_CONFIG,
    ConfigLayout,
    Knowledge,
    Manifest,
    Registry,
    RunTemplates,
    SpecsRules,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class WorkflowProfile(_Frozen):
    """One model's workflow profile."""

    id: str
    display_name: str
    repo_url: str
    pinned_ref: str
    # ISO 4217 code of the model's costs, three upper-case letters.
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    retrieved_inputs: tuple[str, ...] = ()
    config: ConfigLayout = GENERIC_CONFIG
    run: RunTemplates
    specs: SpecsRules


def profile_from_manifest(manifest: Manifest) -> WorkflowProfile:
    """The app's profile for `manifest`: its workflow block and card currency."""
    workflow = manifest.workflow
    return WorkflowProfile(
        id=manifest.id,
        display_name=manifest.display_name,
        repo_url=workflow.repository,
        pinned_ref=workflow.pinned_ref,
        currency=manifest.card.currency,
        retrieved_inputs=workflow.retrieved_inputs,
        config=workflow.config,
        run=workflow.run,
        specs=workflow.specs,
    )


@lru_cache(maxsize=8)
def _load(root: Path) -> dict[str, WorkflowProfile]:
    registry = Registry.open(root)
    return {id_: profile_from_manifest(registry.manifest(id_)) for id_ in registry.ids()}


def profiles() -> dict[str, WorkflowProfile]:
    """Every model's profile under the configured knowledge root, keyed by id."""
    return _load(settings.knowledge_path)


def knowledge_for(model_id: str | None) -> Knowledge:
    """The knowledge handle of `model_id`, general-only without an id."""
    return Registry.open(settings.knowledge_path).knowledge(model_id)


def profile_for_project(project: "Project") -> WorkflowProfile | None:
    """The profile of the project's bound model, `None` for an unbound project."""
    if project.model_id is None:
        return None
    return get_profile(project.model_id)


def get_profile(model_id: str) -> WorkflowProfile | None:
    """The profile for `model_id`, or `None` if it isn't a curated model."""
    return profiles().get(model_id)


_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


def result_pattern(profile: WorkflowProfile) -> re.Pattern[str] | None:
    """The regex a project-relative solved-result path matches in full, or `None`."""
    template = profile.run.verify.get("solved")
    if template is None:
        return None
    parts: list[str] = []
    last = 0
    for match in _PLACEHOLDER.finditer(template):
        parts.append(re.escape(template[last : match.start()]))
        key = match[1]
        if key == "run_dir":
            parts.append(r"(?P<run_dir>(?:[^/]+/)*)")
        elif key == "planning_horizons":
            parts.append(r"(?P<planning_horizons>[^/]+)")
        else:
            parts.append(r"[^/]+")
        last = match.end()
    parts.append(re.escape(template[last:]))
    return re.compile("".join(parts))
