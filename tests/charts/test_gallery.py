"""The gallery cases all render: serialisable, coloured, and covering the registry.

With `CHART_GALLERY_DIR` set every spec is also written as `<case>.json`, the
input of the frontend gallery renderer (`make chart-gallery`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

import pytest

from pypsa_app.backend.services.charts.definition import (
    FORMS,
    AttributeForm,
    StatisticsForm,
)
from tests.charts.gallery_cases import GALLERY_CASES, GalleryCase
from tests.charts.helpers import render_spec

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


def _uncoloured(series: dict[str, Any], path: str) -> list[str]:
    """Where a series or a drawn item names no `colorKey`.

    A series colours itself (a line, a bar group) or colours each of its data
    items (pie slices, sankey and graph nodes, treemap groups and children).
    """
    items = [i for i in series.get("data", []) if isinstance(i, dict)]
    if "colorKey" not in series and not items:
        return [path]
    missing: list[str] = []
    for i, item in enumerate(items):
        where = f"{path}.data[{i}]"
        if "colorKey" not in item:
            missing.append(where)
        if item.get("children"):
            missing += _uncoloured({"data": item["children"]}, f"{where}.children")
    return missing


def _all_zero(series: list[dict[str, Any]]) -> bool:
    """Whether every numeric value a line or bar series plots is zero.

    Only cartesian series are inspected; a frame the engine refuses as empty
    never gets here, but an all-zero one would draw a flat, empty chart.
    """
    values: list[float] = []
    for s in series:
        if s.get("type") not in {"line", "bar"}:
            return False
        for point in s.get("data", []):
            cell = point[-1] if isinstance(point, list) else point
            if isinstance(cell, dict):
                cell = cell.get("value")
            if isinstance(cell, (int, float)):
                values.append(float(cell))
    return bool(values) and all(v == 0.0 for v in values)


@pytest.mark.parametrize("case", GALLERY_CASES, ids=lambda c: c.name)
def test_case_renders(case: GalleryCase, stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get(case.fixture)
    spec = render_spec(
        case.source, case.query, f.records, f.networks, case.form, case.facet
    ).model_dump()

    payload = json.dumps(spec)  # raises on anything unserialisable
    series = spec["option"].get("series", [])
    heatmap = bool(series) and all(s.get("type") == "heatmap" for s in series)
    if heatmap:
        assert spec["option"]["visualMap"]["colorKey"]
    else:
        assert series
        missing = [
            m
            for i, s in enumerate(series)
            for m in _uncoloured(s, f"series[{i}]")
            if "colorKey" not in s
        ]
        assert not missing, f"no colorKey at {missing}"
        # a constant attribute is float noise, snapped to a flat zero by the source
        if case.name != "attribute-line":
            assert not _all_zero(series), "every plotted value is zero"

    out = os.environ.get("CHART_GALLERY_DIR")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        # named as the app resolves them from ChartResponse.networks, never by id
        doc = {
            "case": case.name,
            "source": case.source,
            "form": case.form,
            "networks": [
                {"id": n, "name": f"Network {chr(ord('A') + i)}"}
                for i, n in enumerate(f.networks)
            ],
            "spec": json.loads(payload),
        }
        (Path(out) / f"{case.name}.json").write_text(json.dumps(doc))


def test_every_source_and_form_has_a_case() -> None:
    """Each `(source, form)` of the compatibility table renders a fixture network."""
    assert {(c.source, c.form) for c in GALLERY_CASES} == {
        (source, form) for source, forms in FORMS.items() for form in forms
    }


def test_form_literals_equal_the_table() -> None:
    assert set(get_args(StatisticsForm)) == set(FORMS["statistics"])
    assert set(get_args(AttributeForm)) == set(FORMS["attribute"])


def test_case_names_are_unique() -> None:
    names = [c.name for c in GALLERY_CASES]
    assert len(names) == len(set(names))
