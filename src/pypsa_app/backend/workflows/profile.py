"""Workflow profiles from the manifests of the registry, the only place a model id maps to a repo."""

import re
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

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


class ResolvedWorkflow(NamedTuple):
    """A workflow url's model id and, when curated, its profile."""

    model_id: str | None
    profile: WorkflowProfile | None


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


def knowledge_for(profile: WorkflowProfile | None) -> Knowledge | None:
    """The composed knowledge handle of `profile`'s model, `None` without a profile."""
    if profile is None:
        return None
    return Registry.open(settings.knowledge_path).knowledge(profile.id)


def get_profile(model_id: str) -> WorkflowProfile | None:
    """The profile for `model_id`, or `None` if it isn't a curated model."""
    return profiles().get(model_id)


def model_id_for_url(url: str | None) -> str | None:
    """`url`'s repo basename, lowercased, `.git` stripped, any owner.

    Takes https and scp-like (`git@host:owner/repo.git`) forms.
    """
    if not url:
        return None
    name = re.split(r"[/:]", url.strip().rstrip("/"))[-1]
    return name.removesuffix(".git").lower() or None


def resolve_workflow(url: str | None) -> ResolvedWorkflow:
    """The model id `url` names and its profile, when one is curated."""
    model_id = model_id_for_url(url)
    return ResolvedWorkflow(model_id, get_profile(model_id) if model_id else None)


def profile_for_url(url: str | None) -> WorkflowProfile | None:
    """The profile whose id is `url`'s repo basename, if any."""
    return resolve_workflow(url).profile


def supported_ids() -> list[str]:
    """Every curated model id, for a 422 "unsupported model" message."""
    return list(profiles())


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
