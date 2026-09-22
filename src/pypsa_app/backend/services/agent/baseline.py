"""Baseline execution profiles and runs: what a baseline run needs to invoke a
model the same way its Snakefile does, and finding or dispatching a project's
reference run per model.

Profile code is a pure port of zygon's `referee/workspace.py` (`load_profile`,
`deep_merge`, `effective_config`, `render_templates`, `_render_one`,
`render_targets`) as a pure function seam over an explicit knowledge root and
workdir. Zygon's snakemake-binary resolution and per-model env knobs are not
ported: this app always invokes the standard toolchain, never a machine-local
override.

A model's profile lives at `fixtures/recipes/baseline-<model>/manifest.yaml`
under the knowledge root, alongside its `config[.<variant>].yaml` overlays,
the reference GB config plus per-country variants.

A baseline run executes a model's reference config, read from the knowledge
base's recipe, through the normal runs pipeline. Local backend only in this
phase: an HPC submission would run a bundle-authored overlay in a workdir
snakedispatch never prepared for that model's own toolchain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel
from sqlalchemy import select

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Run, RunStatus

# ModelName is eager, not TYPE_CHECKING-only: BaselineProfile is a pydantic
# model and resolves its field annotations at class-definition time.
from pypsa_app.backend.referee.bundle import ModelName  # noqa: TC001
from pypsa_app.backend.services.projects.workdir import (
    baseline_config_relpath,
    has_workflow_clone,
    project_dir,
    read_baseline_config,
    resolve_workdir_file,
    write_baseline_config,
)
from pypsa_app.backend.services.runs.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import (
        AgentSession,
        Project,
        SnakedispatchBackend,
        User,
    )
    from pypsa_app.backend.referee.bundle import Invocation

VARIANT_RE = re.compile(r"^config(\.[a-z0-9]+)?\.yaml$")
DEFAULT_VARIANT = "config.yaml"

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_MISSING = object()


class ProfileError(DomainError):
    """A baseline profile could not be loaded or rendered."""

    status_code = 422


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


_VERIFY_STAGE_ORDER: tuple[str, ...] = ("prepared", "solved")


def run_targets(profile: BaselineProfile, invocation: Invocation | None) -> list[str]:
    """Target templates, the invocation's when it overrides them, else the
    profile's own extended by `extra_targets`. Extending is the default,
    used as long as the baseline heads stay buildable.
    """
    if invocation is not None and invocation.targets is not None:
        return list(invocation.targets)
    extra = list(invocation.extra_targets) if invocation is not None else []
    return list(profile.targets) + extra


def verify_pairs(
    profile: BaselineProfile, invocation: Invocation | None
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


class BaselineError(DomainError):
    """A baseline could not be ensured. Client-facing."""

    status_code = 422


class BaselineOverlayMissingError(DomainError):
    """A baseline run's overlay config no longer exists in the workdir."""

    status_code = 409


@dataclass(frozen=True)
class BaselineState:
    """One baseline run's status and where its solved network lands."""

    run_id: uuid.UUID
    status: RunStatus
    variant: str
    solved_path: str
    ready: bool


def _solved_exists(project: Project, solved_path: str) -> bool:
    """Whether the solved network the profile names has actually been written."""
    try:
        resolve_workdir_file(project, solved_path)
    except InvalidPathError:
        return False
    return True


def baseline_state(project: Project, run: Run, *, model: ModelName) -> BaselineState:
    """One baseline run's state, its solved path rendered from its own overlay.

    Reads the overlay back from the workdir rather than trusting a caller's
    copy, so the state always reflects what the run actually shipped with.
    """
    configfile = run.configfile
    if configfile is None:
        msg = f"baseline run {run.id} has no configfile"
        raise BaselineError(msg)
    variant = configfile.rsplit("/", 1)[-1]
    profile = load_profile(settings.knowledge_path, model)
    try:
        overlay_text = read_baseline_config(project, variant)
    except FileNotFoundError as exc:
        msg = "Baseline overlay is missing from the workdir"
        raise BaselineOverlayMissingError(msg) from exc
    cfg = effective_config(project_dir(project), overlay_text)
    solved_path = solved_network_path(profile, cfg)
    ready = run.status == RunStatus.COMPLETED and _solved_exists(project, solved_path)
    return BaselineState(
        run_id=run.id,
        status=run.status,
        variant=variant,
        solved_path=solved_path,
        ready=ready,
    )


def find_baseline(db: Session, project: Project, variant: str) -> Run | None:
    """The project's most recent non-dead baseline run for ``variant``.

    A run that already failed, crashed or was cancelled does not count, so a
    later `ensure_baseline` starts a fresh one instead of returning a dead run.
    """
    dead = TERMINAL_STATUSES - {RunStatus.COMPLETED}
    return db.scalars(
        select(Run)
        .where(
            Run.project_id == project.id,
            Run.kind == "baseline",
            Run.configfile == baseline_config_relpath(variant),
            Run.status.notin_(dead),
        )
        .order_by(Run.created_at.desc())
    ).first()


def ready_baseline(
    db: Session, project: Project, *, model: ModelName, variant: str | None = None
) -> Run | None:
    """The newest completed baseline whose solved network exists.

    Any variant when ``variant`` is None, otherwise scoped to the one given.
    """
    query = select(Run).where(
        Run.project_id == project.id,
        Run.kind == "baseline",
        Run.status == RunStatus.COMPLETED,
    )
    if variant is not None:
        query = query.where(Run.configfile == baseline_config_relpath(variant))
    query = query.order_by(Run.created_at.desc())
    for run in db.scalars(query):
        if baseline_state(project, run, model=model).ready:
            return run
    return None


async def ensure_baseline(
    db: Session,
    *,
    user: User,
    session: AgentSession,
    project: Project,
    backend: SnakedispatchBackend,
    model: ModelName,
    variant: str,
) -> tuple[Run, bool]:
    """Find the project's baseline run for ``model``/``variant``, or dispatch one.

    Mirrors `create_agent_run`'s workflow handling: a registered project runs
    in place, a provisioned one runs its pinned workflow.
    """
    # Lazy: services.runs.dispatch reaches tasks -> tasks.flows ->
    # services.agent.turns -> services.agent.monitors -> services.agent.bundle,
    # which imports the pure profile helpers back out of this module. An
    # eager import here closes that cycle and breaks a cold import of this
    # module; ensure_baseline is the only function that needs dispatch_run.
    from pypsa_app.backend.services.runs.dispatch import (  # noqa: PLC0415
        RunCreateParams,
        dispatch_run,
    )

    if backend.url != LOCAL_BACKEND_URL:
        msg = "Baseline runs execute on the local backend only in this phase"
        raise BaselineError(msg)

    existing = find_baseline(db, project, variant)
    if existing is not None:
        return existing, False

    profile = load_profile(settings.knowledge_path, model)
    overlay_text = read_variant(settings.knowledge_path, model, variant)
    relpath = write_baseline_config(project, variant, overlay_text)
    cfg = effective_config(project_dir(project), overlay_text)
    targets = render_templates(profile.targets, cfg)

    if project.path is not None:
        if not has_workflow_clone(project):
            msg = "registered project directory is unavailable"
            raise BaselineError(msg)
        workflow = project.path
    elif project.workflow_url:
        workflow = project.workflow_url
    else:
        msg = "Project has no workflow pinned; call create_workspace first"
        raise BaselineError(msg)

    params = RunCreateParams(
        workflow=workflow,
        configfile=relpath,
        snakemake_args=targets,
        agent_session_id=session.id,
        kind="baseline",
    )
    run = await dispatch_run(
        db, user=user, project=project, backend=backend, params=params
    )
    return run, True


__all__ = [
    "DEFAULT_VARIANT",
    "VARIANT_RE",
    "BaselineError",
    "BaselineOverlayMissingError",
    "BaselineProfile",
    "BaselineState",
    "ProfileError",
    "baseline_state",
    "deep_merge",
    "deep_set",
    "effective_config",
    "ensure_baseline",
    "find_baseline",
    "list_variants",
    "load_profile",
    "read_variant",
    "ready_baseline",
    "render_templates",
    "run_targets",
    "solved_network_path",
    "verify_pairs",
]
