"""Custom figure bundles: `.pypsa-app/figures/<id>/` dirs holding `figure.json`,
`generate.py` and `meta.json`, written and validated only by the api.

A bundle id is the phase 2 grammar (32 lowercase hex, no suffix,
`kernel.workdir.PROJECT_FIGURE_ID_RE`). `generate.py` is stored verbatim and
never executed here -- the VM script runner is what runs it, with the
project's records bound read-only.
"""

import logging
import re
import uuid
from collections.abc import Iterable
from datetime import datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import (
    PROJECT_FIGURE_ID_RE,
    project_dir,
    project_figure_dir,
    project_figure_file_path,
    project_figures_root,
    read_project_figure_file,
    write_project_figure_bundle,
)
from pypsa_app.backend.models import utcnow
from pypsa_app.backend.schemas.figures import FigureMetaResponse, FigureNetworkRef
from pypsa_app.backend.services import execution
from pypsa_app.backend.services.figures.spec import (
    FigureSpecError,
    render_findings,
    validate_figure,
)
from pypsa_app.backend.services.networks.store import optional_network, require_network
from runner.percall.figure_run import FigureRunRequest
from runner.percall.models import ExecConfig, ExecProject, ProjectNetworkInfo

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

# How much of a failing script's stderr rides along with its error text, so
# a traceback stays legible without the flow's result growing unbounded.
STDERR_TAIL_CHARS = 4000

_FIGURE_DIRECTIVE_RE = re.compile(
    r'^::figure\{.*?\bid="([0-9a-f]{32})".*\}\s*$', re.MULTILINE
)

BUNDLE_FILES = ("figure.json", "generate.py", "meta.json")

# A chart spec's own cap, independent of the network-upload limit
# (max_upload_size_mb defaults to 2000 MB, sized for streamed network files).
# A figure.json is buffered in memory and json.loads'ed, which can expand
# several-fold, so it gets a small cap of its own. 8 MiB comfortably covers
# the spec's 200k-cell dataset cap (a few MB of JSON) with headroom.
FIGURE_JSON_MAX_BYTES = 8 * 1024 * 1024

# generate.py is a Python source file the agent writes and a human may edit.
# Well beyond any real script, this is a sanity cap, not a quota.
SCRIPT_MAX_CHARS = 100_000


class FigureMeta(BaseModel):
    """A bundle's `meta.json`. `created_at`/`updated_at` are always stamped by
    `create_bundle`/`replace_figure_json`, so a caller building one to pass in
    need not set them."""

    title: str = Field(min_length=1, max_length=255)
    subtitle: str | None = None
    caption: str | None = None
    source: str | None = None
    networks: list[str] | Literal["custom"]
    session_id: UUID | None = None
    # The chart's name label, the anchor an analyst drew it under
    # (fig-result, net-cost, ...); None for a bundle
    # a script authored outside the analysts' flow.
    anchor: str | None = None
    # The draw kind (the analyst's vocabulary: cost_compare, capacity_bars,
    # grouped_bars, ...), so a reader can tell what a chart shows.
    kind: str | None = None
    # False for a bundle the app drew from numbers or a record with no
    # script of its own: nothing to rerun, so regenerate refuses it.
    regenerable: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class FigureBundle(NamedTuple):
    """A bundle's script and meta, as `read_bundle` hands them back."""

    figure_id: str
    script: str
    meta: FigureMeta


class FigureListItem(NamedTuple):
    """One bundle's id and meta, as `list_bundles` hands them back."""

    figure_id: str
    meta: FigureMeta


class FigureBundleError(DomainError):
    """A bundle write or rerun was refused: figure.json failed validation, a
    regenerate script run failed, or code execution is disabled
    instance-wide. The detail is the rendered findings, or for a failed run,
    the error message and a stderr tail."""

    status_code = 422


class FigureNotFoundError(DomainError):
    """No bundle exists at this figure_id."""

    status_code = 404

    def __init__(self, detail: str = "Figure not found") -> None:
        super().__init__(detail, status_code=404)


def resolve_figure_networks(
    project: "Project", paths: list[str]
) -> list[str] | Literal["custom"]:
    """The networks a figure bundle cites, checked against the project.

    An empty list is the "custom" sentinel for a figure with no source
    network; otherwise 404 unless every path names a ready network. Each path
    is stored in its canonical project-relative spelling, duplicates dropped.
    """
    if not paths:
        return "custom"
    canonical = list(dict.fromkeys(PurePosixPath(path).as_posix() for path in paths))
    for path in canonical:
        require_network(project, path)
    return canonical


def figure_meta_response(project: "Project", meta: FigureMeta) -> FigureMetaResponse:
    """`meta` as served, each cited path flagged when its record is gone."""
    networks: list[FigureNetworkRef] | Literal["custom"] = (
        "custom"
        if meta.networks == "custom"
        else [
            FigureNetworkRef(path=path, missing=optional_network(project, path) is None)
            for path in meta.networks
        ]
    )
    return FigureMetaResponse(**{**meta.model_dump(), "networks": networks})


def figure_directive(figure_id: str) -> str:
    """The directive text a bundle is referenced by, in chat and in Findings."""
    return f'::figure{{id="{figure_id}"}}'


def _validate(figure_json: bytes) -> None:
    try:
        validate_figure(figure_json, max_bytes=FIGURE_JSON_MAX_BYTES)
    except FigureSpecError as exc:
        raise FigureBundleError(render_findings(exc.findings)) from exc


def create_bundle(
    project: "Project", *, figure_json: bytes, script: str, meta: FigureMeta
) -> str:
    """Validate figure_json, mint a new bundle id, and write all three files.

    Validation runs before the id is minted or anything touches disk, so a
    rejected upload leaves no bundle directory behind. An empty `script` is
    a chart the app drew itself (a template over the analyst's numbers or a
    network record): `generate.py` is written empty and the meta stamped
    `regenerable=False`, so nothing ever tries to rerun it.
    """
    _validate(figure_json)
    figure_id = uuid.uuid4().hex
    now = utcnow()
    stamped = meta.model_copy(
        update={
            "created_at": now,
            "updated_at": now,
            "regenerable": bool(script.strip()),
        }
    )
    write_project_figure_bundle(
        project,
        figure_id,
        {
            "figure.json": figure_json,
            "generate.py": script.encode(),
            "meta.json": stamped.model_dump_json().encode(),
        },
    )
    return figure_id


def read_bundle(project: "Project", figure_id: str) -> FigureBundle:
    """Read a bundle's script and meta back. `FigureNotFoundError` when no
    bundle exists at `figure_id` (a malformed id 404s earlier, out of
    `project_figure_dir`, before any filesystem access)."""
    if not project_figure_dir(project, figure_id).is_dir():
        raise FigureNotFoundError
    script = read_project_figure_file(project, figure_id, "generate.py").decode()
    meta = FigureMeta.model_validate_json(
        read_project_figure_file(project, figure_id, "meta.json")
    )
    return FigureBundle(figure_id=figure_id, script=script, meta=meta)


def bundle_exists(project: "Project", figure_id: str) -> bool:
    """Whether a bundle dir exists at `figure_id`; a malformed id is False,
    never a raise, so the referee can resolve any model-written id safely."""
    if not PROJECT_FIGURE_ID_RE.fullmatch(figure_id):
        return False
    return project_figure_dir(project, figure_id).is_dir()


def require_regenerable(project: "Project", figure_id: str) -> FigureBundle:
    """`read_bundle`, refusing a bundle with no script to rerun."""
    bundle = read_bundle(project, figure_id)
    if not bundle.meta.regenerable:
        msg = (
            "This figure was drawn by the app from its network data and has "
            "no script to rerun; ask the assistant to draw it again instead"
        )
        raise FigureBundleError(msg)
    return bundle


def list_session_bundles(project: "Project", session_id: UUID) -> list[FigureListItem]:
    """The bundles one session created, oldest first: what its Findings can
    hold."""
    mine = [b for b in list_bundles(project) if b.meta.session_id == session_id]
    mine.sort(key=lambda item: item.meta.created_at)
    return mine


def parse_figure_directives(text: str) -> list[tuple[int, str]]:
    """`(offset, id)` of each line-anchored `::figure{...}` directive carrying an id."""
    return [(m.start(), m.group(1)) for m in _FIGURE_DIRECTIVE_RE.finditer(text)]


def read_bundle_metas(
    project: "Project", figure_ids: Iterable[str]
) -> dict[str, FigureMeta]:
    """Read each bundle's `meta.json` once, skipping missing or unparsable bundles."""
    metas: dict[str, FigureMeta] = {}
    for figure_id in figure_ids:
        if not project_figure_dir(project, figure_id).is_dir():
            continue
        try:
            metas[figure_id] = FigureMeta.model_validate_json(
                project_figure_file_path(project, figure_id, "meta.json").read_bytes()
            )
        except (OSError, ValidationError):
            logger.warning(
                "Skipping figure bundle with missing or invalid meta.json",
                extra={"project_id": str(project.id), "figure_id": figure_id},
                exc_info=True,
            )
    return metas


def list_bundles(project: "Project") -> list[FigureListItem]:
    """Every bundle under the project's figures root, newest-updated first.

    A missing figures root lists as empty rather than raising: a project with
    no bundles yet has never had the dir created. A child dir whose name
    doesn't match the bundle id grammar is silently skipped (nothing else
    should live there); one whose `meta.json` is missing or fails to parse is
    skipped too, but logged, so one corrupt bundle doesn't 500 the rest of the
    list (fault isolation).
    """
    root = project_figures_root(project)
    if not root.is_dir():
        return []
    items = []
    for child in root.iterdir():
        if not child.is_dir() or not PROJECT_FIGURE_ID_RE.fullmatch(child.name):
            continue
        try:
            meta = FigureMeta.model_validate_json((child / "meta.json").read_bytes())
        except (OSError, ValidationError):
            logger.warning(
                "Skipping figure bundle with missing or invalid meta.json",
                extra={"project_id": str(project.id), "figure_id": child.name},
                exc_info=True,
            )
            continue
        items.append(FigureListItem(figure_id=child.name, meta=meta))
    items.sort(key=lambda item: item.meta.updated_at, reverse=True)
    return items


def replace_figure_json(
    project: "Project", figure_id: str, figure_json: bytes
) -> FigureMeta:
    """Validate and rewrite a bundle's figure.json in place, bumping updated_at.

    `generate.py` is rewritten with its own unchanged bytes, so the atomic
    three-file write (`write_project_figure_bundle`) never has to special-case
    a partial replace -- the script is untouched in effect, just re-copied.
    """
    if not project_figure_dir(project, figure_id).is_dir():
        raise FigureNotFoundError
    _validate(figure_json)

    script = read_project_figure_file(project, figure_id, "generate.py")
    meta = FigureMeta.model_validate_json(
        read_project_figure_file(project, figure_id, "meta.json")
    )
    updated = meta.model_copy(update={"updated_at": utcnow()})
    write_project_figure_bundle(
        project,
        figure_id,
        {
            "figure.json": figure_json,
            "generate.py": script,
            "meta.json": updated.model_dump_json().encode(),
        },
    )
    return updated


async def regenerate_bundle(
    project: "Project",
    figure_id: str,
    *,
    user_id: str,
    exec_config: dict[str, Any],
    networks: list[dict[str, str]],
    live_run_id: str | None = None,
) -> FigureMeta:
    """Rerun a bundle's stored script and re-validate its output.

    The human pill's path: `create_figure`/`regenerate_figure` run the same
    script through their own executor instead, but both re-validate through
    `replace_figure_json`.
    """
    bundle = require_regenerable(project, figure_id)
    workdir = str(project_dir(project))
    request = FigureRunRequest(
        user_id=user_id,
        script=bundle.script,
        exec=ExecConfig.model_validate(exec_config),
        project=ExecProject(
            project_id=str(project.id),
            workdir=workdir,
            networks=[ProjectNetworkInfo.model_validate(n) for n in networks],
            live_run_id=live_run_id,
        ),
    )
    result = await execution.run_figure_script(request)
    if not result.ok:
        error = result.error or "The script failed"
        # The host workdir path and each network's record path are
        # filesystem detail a DomainError detail must not carry (see
        # backend/errors.py). A traceback line naming either is relativised
        # before the tail is kept, record paths first since they live under the workdir.
        stderr = result.stderr
        for net in networks:
            stderr = stderr.replace(net["record_path"], f"<record {net['path']}>")
        stderr = stderr.replace(workdir, ".")
        tail = stderr[-STDERR_TAIL_CHARS:]
        detail = f"{error}\n{tail}"
        raise FigureBundleError(detail)
    figure_json = (result.figure_json or "").encode()
    return replace_figure_json(project, figure_id, figure_json)
