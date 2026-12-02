"""Every gallery case renders to its committed payload fixture, the input of the
frontend gallery (`frontend/app/src/features/charts/gallery/fixtures/`).

A diff against the committed file fails; `UPDATE_GALLERY=1` rewrites it, which
`make chart-gallery` sets.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.schemas.chart_inputs import GeometryData, GridData
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    ChartNetwork,
    ChartRenderResponse,
    DispatchData,
    GeoData,
    GraphData,
    SankeyData,
    TableData,
    TreeData,
    TreeNode,
)
from pypsa_app.backend.services.charts.definition import parse_definition, source_of
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.render import chart_response
from tests.backend.services.charts.gallery_cases import (
    GALLERY_CASES,
    INPUTS,
    GalleryCase,
    gallery_params,
)
from tests.backend.services.charts.helpers import bound_over
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartData
    from tests.recordstats.fixtures import Fixture, FixtureStore

FIXTURES = (
    Path(__file__).resolve().parents[4]
    / "frontend/app/src/features/charts/gallery/fixtures"
)
UPDATE_HINT = (
    "run UPDATE_GALLERY=1 uv run pytest tests/backend/services/charts/test_gallery.py "
    "(what make chart-gallery does) to rewrite it"
)


def file_response(case: GalleryCase, workdir: Path) -> ChartRenderResponse:
    """The file case drawn over copies of its gallery inputs in `workdir`, the
    files' relative paths standing in as ids.
    """
    for name in case.files:
        shutil.copy(INPUTS / name, workdir / name)
    raw = {
        "source": case.source,
        "form": case.form,
        "query": case.query,
        "files": list(case.files),
        **({"facet": case.facet} if case.facet else {}),
        **case.extras,
    }
    definition = parse_definition(raw)
    payload = render_definition(
        definition, bound_over("files", {name: workdir / name for name in case.files})
    )
    return chart_response(definition, payload, [])


def gallery_response(case: GalleryCase, fixture: Fixture) -> ChartRenderResponse:
    """The case drawn over `fixture` as `render_chart_response` would, with
    stable network ids and names (`network-a`: `Network A`) in place of the
    fixture's per-session ids.
    """
    letters = [chr(ord("a") + i) for i in range(len(fixture.networks))]
    ids = [f"network-{letter}" for letter in letters]
    raw = {
        "source": case.source,
        "form": case.form,
        "query": case.query,
        "networks": ids,
        **({"facet": case.facet} if case.facet else {}),
        **case.extras,
    }
    definition = parse_definition(raw)
    payload = render_definition(
        definition, bound_over("records", dict(zip(ids, fixture.records, strict=True)))
    )
    networks = [
        ChartNetwork(id=i, name=f"Network {letter.upper()}")
        for i, letter in zip(ids, letters, strict=True)
    ]
    return chart_response(definition, payload, networks)


def _stable(value: object) -> object:
    """`value` with every float cut to 10 significant digits.

    Reductions differ in their last bits across platforms (Linux CI against a
    macOS dev box), so full precision would make the fixture machine-specific.
    """
    if isinstance(value, float):
        return float(f"{value:.10g}")
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def fixture_text(response: ChartRenderResponse) -> str:
    """The fixture file's exact content: a sorted, indented JSON dump."""
    dumped = _stable(response.model_dump(mode="json"))
    return json.dumps(dumped, sort_keys=True, indent=1) + "\n"


def _leaves(node: TreeNode) -> list[TreeNode]:
    if not node.children:
        return [node]
    return [leaf for child in node.children for leaf in _leaves(child)]


def carrier_ids(data: ChartData) -> set[str] | None:
    """The carrier ids the data names, None when it has no carrier dimension."""
    if isinstance(data, TableData):
        if "carrier" not in data.columns:
            return None
        at = data.columns.index("carrier")
        return {str(row[at]) for row in data.rows}
    if isinstance(data, SankeyData):
        return {n.id for n in data.nodes if n.dimension == "carrier"}
    if isinstance(data, TreeData):
        return {leaf.name for leaf in _leaves(data.root)}
    if isinstance(data, GraphData):
        return {n.id for n in data.nodes if n.dimension == "carrier"}
    if isinstance(data, GridData | GeometryData):
        return None
    if isinstance(data, DispatchData):
        return {data.carrier}
    assert isinstance(data, GeoData)
    return {s.carrier for pie in data.pies for s in pie.slices}


def numbers(data: ChartData) -> list[float]:
    """Every number the data plots."""
    if isinstance(data, TableData):
        at = data.columns.index("value")
        return [float(row[at]) for row in data.rows if row[at] is not None]  # type: ignore[arg-type]
    if isinstance(data, SankeyData):
        return [link.value for link in data.links]
    if isinstance(data, TreeData):
        return [leaf.value for leaf in _leaves(data.root) if leaf.value is not None]
    if isinstance(data, GraphData):
        return [c for n in data.nodes for c in (n.x, n.y)]
    if isinstance(data, GridData):
        return [v for row in data.values for v in row if v is not None]
    if isinstance(data, GeometryData):
        return [
            float(v)
            for f in data.features
            if data.value is not None
            and isinstance(v := f["properties"].get(data.value), int | float)
        ]
    if isinstance(data, DispatchData):
        series = [
            data.discharge,
            data.charge,
            data.output,
            data.state_of_charge or [],
        ]
        return [v for column in series for v in column if v is not None] + [
            c for c in (data.power_capacity, data.energy_capacity) if c is not None
        ]
    assert isinstance(data, GeoData)
    return [s.value for pie in data.pies for s in pie.slices]


@pytest.mark.parametrize("case", gallery_params())
def test_case_matches_its_fixture(
    case: GalleryCase, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    if case.fixture is None:
        response = file_response(case, tmp_path)
    else:
        stats_fixtures: FixtureStore = request.getfixturevalue("stats_fixtures")
        response = gallery_response(case, stats_fixtures.get(case.fixture))
    text = fixture_text(response)
    path = FIXTURES / f"{case.name}.json"
    if os.environ.get("UPDATE_GALLERY") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert path.exists(), f"{path.name} is missing; {UPDATE_HINT}"
    assert path.read_text() == text, (
        f"{path.name} differs from the render; {UPDATE_HINT}"
    )

    carriers = carrier_ids(response.data)
    if carriers is not None:
        assert carriers, "the chart has a carrier dimension but names no carrier"
    values = numbers(response.data)
    assert values
    if case.name == "attribute.line":
        # a constant attribute is float noise, snapped to a flat zero by the source
        assert all(v == 0.0 for v in values)
    else:
        assert any(v != 0.0 for v in values), "every plotted value is zero"


def test_the_fixture_files_are_the_cases() -> None:
    assert {p.name for p in FIXTURES.glob("*.json")} == {
        f"{c.name}.json" for c in GALLERY_CASES
    }


def test_every_source_and_form_has_a_case() -> None:
    """Each form of each variant has a gallery case."""
    assert {(c.source, c.form) for c in GALLERY_CASES} == {
        (source_of(variant), form)
        for variant in CHART_VARIANTS
        for form in variant.FORMS  # type: ignore[attr-defined]
    }


def test_case_names_are_unique_and_name_source_and_form() -> None:
    names = [c.name for c in GALLERY_CASES]
    assert len(names) == len(set(names))
    for case in GALLERY_CASES:
        assert case.name.split(".")[:2] == [case.source, case.form]


def test_gallery_params_sit_in_their_fixture_groups() -> None:
    params = gallery_params()
    assert [p.id for p in params] == [c.name for c in GALLERY_CASES]
    for param, case in zip(params, GALLERY_CASES, strict=True):
        marks = [m.mark for m in param.marks]
        if case.fixture is None:
            assert marks == []
        else:
            assert group_of(case.fixture).mark in marks
