"""Draw a chart through a figure template and store it as a project figure bundle.

The analysts' draw tools hand over numbers and a kind; the template lays the
chart out, the validator checks it, and it lands as a bundle under
`.pypsa-app/figures/<id>/` with an empty `generate.py` (nothing to rerun,
`meta.regenerable` False) and the anchor name it was drawn under in its
meta, so chat and Findings reference it by one `::figure{id="..."}`
directive. A capacity map's regions are the GeoJSON the analyst wrote under
the session's chart dir, loaded here so the numbers in the tool call stay
small.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.agent.figure_templates import (
    FigureTemplateError,
    draw_with_notes,
)
from pypsa_app.backend.services.figure_bundles import (
    FigureMeta,
    create_bundle,
    replace_figure_json,
)
from pypsa_app.backend.services.projects.workdir import project_dir

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import Project

# Where the analyst writes chart inputs, checkout-relative; the one
# dot-prefixed place a regions file may come from.
CHART_DIR = ".pypsa-app/charts"
_REGIONS_MAX_BYTES = 8 * 1024 * 1024


def _load_regions(project: Project, rel_path: str) -> dict[str, Any]:
    parts = PurePosixPath(rel_path).parts
    if (
        PurePosixPath(rel_path).is_absolute()
        or ".." in parts
        or not rel_path.startswith(CHART_DIR + "/")
    ):
        msg = f"regions_file must be a path under {CHART_DIR}/, got {rel_path!r}"
        raise FigureTemplateError(msg)
    path = project_dir(project) / rel_path
    try:
        if path.stat().st_size > _REGIONS_MAX_BYTES:
            msg = "the regions file is over 8 MiB; simplify the geometry first"
            raise FigureTemplateError(msg)
        regions = json.loads(path.read_bytes())
    except OSError as exc:
        msg = f"could not read regions_file {rel_path!r}: {exc.strerror}"
        raise FigureTemplateError(msg) from exc
    except ValueError as exc:
        msg = f"regions_file {rel_path!r} is not valid JSON"
        raise FigureTemplateError(msg) from exc
    if not isinstance(regions, dict):
        msg = f"regions_file {rel_path!r} must hold a GeoJSON FeatureCollection"
        raise FigureTemplateError(msg)
    return regions


def store_drawn_figure(  # noqa: PLR0913
    project: Project,
    *,
    session_id: uuid.UUID,
    figure_json: bytes,
    title: str,
    caption: str,
    anchor: str,
    kind: str,
    networks: list[uuid.UUID] | None,
    figure_id: str | None,
) -> tuple[str, FigureMeta]:
    """Store validated chart bytes as a scriptless bundle, or replace one.

    `figure_id` names an existing bundle of the project to overwrite in
    place (its meta, anchor included, stays as it was); otherwise a new one
    is minted with `anchor`/`kind` recorded and `networks` the source
    records, "custom" when the numbers came from nowhere in particular.
    """
    if figure_id is not None:
        return figure_id, replace_figure_json(project, figure_id, figure_json)
    meta = FigureMeta(
        title=title,
        caption=caption or None,
        networks=networks or "custom",
        session_id=session_id,
        anchor=anchor,
        kind=kind,
    )
    new_id = create_bundle(project, figure_json=figure_json, script="", meta=meta)
    return new_id, meta


def draw_and_store(  # noqa: PLR0913
    project: Project,
    *,
    session_id: uuid.UUID,
    kind: str,
    data: dict[str, Any],
    title: str,
    caption: str,
    anchor: str,
    figure_id: str | None,
    regions_file: str | None,
    networks: list[uuid.UUID] | None = None,
    kind_label: str | None = None,
) -> tuple[str, FigureMeta, list[str]]:
    """The template's figure, validated, stored as a bundle: its id, meta and
    the template's notes on what it did to the data (a unit scaled, say).

    `kind` picks the template; `kind_label` is what the meta records when the
    caller's own vocabulary differs (a network figure's `cost_compare` drawn
    through the `cost_breakdown` template).
    """
    payload = dict(data)
    if regions_file:
        payload["regions"] = _load_regions(project, regions_file)
    drawn = draw_with_notes(kind, payload)
    stored_id, meta = store_drawn_figure(
        project,
        session_id=session_id,
        figure_json=json.dumps(drawn.figure).encode(),
        title=title,
        caption=caption,
        anchor=anchor,
        kind=kind_label or kind,
        networks=networks,
        figure_id=figure_id,
    )
    return stored_id, meta, drawn.notes
