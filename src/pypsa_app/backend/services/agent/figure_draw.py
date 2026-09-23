"""Draw a results chart through a figure template and store it for the session.

The results analyst's `draw_figure` tool hands over numbers and a kind; the
template lays the chart out, the validator checks it, and it is stored like
any attached `figure.json`. A capacity map's regions are the GeoJSON the
analyst wrote under the session's chart dir, loaded here so the numbers in
the tool call stay small.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.agent.figure_templates import (
    FigureTemplateError,
    draw,
)
from pypsa_app.backend.services.agent.figures import store_figure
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


def draw_and_store(
    project: Project,
    session_id: uuid.UUID,
    *,
    kind: str,
    data: dict[str, Any],
    figure_id: str | None,
    regions_file: str | None,
    max_bytes: int,
) -> str:
    """The stored figure's id: the template's figure, validated, on disk."""
    payload = dict(data)
    if regions_file:
        payload["regions"] = _load_regions(project, regions_file)
    figure = draw(kind, payload)
    encoded = json.dumps(figure).encode()
    return store_figure(
        project, session_id, f"{kind}.json", [encoded], max_bytes, replace=figure_id
    )
