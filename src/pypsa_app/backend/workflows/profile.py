"""Workflow profiles: per-model data loaded from packaged YAML.

The only place a model id maps to a repo. Imports no settings and reads only
the packaged files, at import, so a malformed profile refuses to boot.
"""

import re
from pathlib import Path
from typing import Any, Literal, NamedTuple, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from knowledge import Model

VerifyStage = Literal["prepared", "solved", "collected"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ConfigLayout(_Frozen):
    """Where a workflow keeps its stock and installed config files."""

    # Candidates, first present wins.
    defaults: tuple[str, ...]
    # The user's config candidates, layered on top of the default.
    installed: tuple[str, ...]
    schema_file: str | None = None


GENERIC_CONFIG = ConfigLayout(
    defaults=("config/config.default.yaml", "config.default.yaml"),
    installed=("config/config.yaml", "config.yaml"),
)


class RunTemplates(_Frozen):
    """What a bundle run builds and verifies, as `{dotted.key}` templates."""

    targets: tuple[str, ...]
    verify: dict[VerifyStage, str]
    base_config: dict[str, Any] = {}
    # Dotted config keys. Each non-empty value is joined with a trailing `/`
    # into the derived `{run_dir}` placeholder.
    run_dir: tuple[str, ...] = ()


class SpecsRules(_Frozen):
    """The specs a model requires from pre-bundle."""

    keys: tuple[str, ...]
    min_nodes_all_countries: int | None = None
    single_horizon_overnight: bool = False
    # The coupled sectors a `sectors` spec may name, besides power only.
    sectors: tuple[str, ...] = ()
    # Spec key id to the dotted config path it sets, `sectors` names the block of sector toggles.
    config_paths: dict[str, str] = {}

    @model_validator(mode="after")
    def _sectors_need_their_block(self) -> Self:
        if self.sectors and "sectors" not in self.config_paths:
            msg = "specs.sectors needs a specs.config_paths.sectors entry"
            raise ValueError(msg)
        return self


class WorkflowProfile(_Frozen):
    """One model's workflow profile."""

    id: str
    display_name: str
    repo_url: str
    pinned_ref: str
    # ISO 4217 code of the model's costs, three upper-case letters.
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    retrieved_inputs: tuple[str, ...] = ()
    knowledge_model: Model | None = None
    config: ConfigLayout = GENERIC_CONFIG
    run: RunTemplates
    specs: SpecsRules


class ResolvedWorkflow(NamedTuple):
    """A workflow url's model id and, when curated, its profile."""

    model_id: str | None
    profile: WorkflowProfile | None


def load_profiles(directory: Path) -> dict[str, WorkflowProfile]:
    """Every `*.yaml` profile in `directory`, keyed by id.

    Raises `ValueError` on a malformed file, an unknown field, or a file stem
    that differs from the profile's `id`.
    """
    profiles: dict[str, WorkflowProfile] = {}
    for path in sorted(directory.glob("*.yaml")):
        try:
            profile = WorkflowProfile.model_validate(yaml.safe_load(path.read_text()))
        except (yaml.YAMLError, ValidationError) as exc:
            msg = f"invalid workflow profile {path.name}: {exc}"
            raise ValueError(msg) from exc
        if profile.id != path.stem:
            msg = (
                f"workflow profile {path.name} has id {profile.id!r}, "
                f"expected {path.stem!r}"
            )
            raise ValueError(msg)
        profiles[profile.id] = profile
    return profiles


PROFILES: dict[str, WorkflowProfile] = load_profiles(Path(__file__).parent / "profiles")


def get_profile(model_id: str) -> WorkflowProfile | None:
    """The profile for `model_id`, or `None` if it isn't a curated model."""
    return PROFILES.get(model_id)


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
    return list(PROFILES)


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
