"""The gallery cases all render: serialisable, coloured, and covering the registry.

With `CHART_GALLERY_DIR` set every spec is also written as `<case>.json`, the
input of the frontend gallery renderer (`make chart-gallery`). The sweep draws
every `SweepCase` over every corpus record into `<case>--<slug>.json`, where a
refusal is the doc's `error` rather than a failure (`make chart-sweep`); the
catalogue sweep does the same for every #412 plot, with the definition chosen
from the record's profile and a plot that does not apply as `skipped`.
`CHART_SWEEP_TILES` (a tile cache folder) gives the sweep's maps their OSM
context from the app's pinned tile build; without it they stand on bare land.
"""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

import pytest

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.charts.catalogue import PLOTS, Plot
from pypsa_app.backend.services.charts.definition import (
    FORMS,
    AttributeForm,
    StatisticsForm,
    parse_definition,
)
from pypsa_app.backend.services.charts.inputs import osm
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.registry import (
    INPUTS,
    render_definition,
)
from pypsa_app.backend.settings import Settings
from recordstats.errors import RecordStatsError
from tests.charts.gallery_cases import (
    GALLERY_CASES,
    INPUT_CASES,
    STORE_CASES,
    SWEEP_CASES,
    GalleryCase,
    InputCase,
    SweepCase,
)
from tests.charts.helpers import render_spec
from tests.corpus.manifest import load_manifest
from tests.helpers.settings import settings_override
from tests.helpers.storedata import write_demo_store
from tests.helpers.tiles import SyntheticTileStore

if TYPE_CHECKING:
    from tests.corpus.store import CorpusStore
    from tests.statistics.fixtures import FixtureStore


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


def _check_spec(spec: dict[str, Any], *, zero_ok: bool = False) -> str:
    """The flat assertions on a rendered spec; returns its JSON payload."""
    payload = json.dumps(spec)  # raises on anything unserialisable
    series = spec["option"].get("series", [])
    # a heatmap, a shaded map or a cell raster colours through its visualMap's ramp
    shaded = bool(series) and all(
        s.get("type") in {"heatmap", "map", "custom"} or "mapRole" in s for s in series
    )
    if shaded and "visualMap" in spec["option"]:
        assert spec["option"]["visualMap"]["colorKey"]
    else:
        assert series
        missing = [
            m
            for i, s in enumerate(series)
            for m in _uncoloured(s, f"series[{i}]")
            # a map's context series are themed by role, never by a colorKey;
            # so are a comparison's totals, footings and range rules
            if "colorKey" not in s and "mapRole" not in s and "role" not in s
        ]
        assert not missing, f"no colorKey at {missing}"
        if not zero_ok:
            assert not _all_zero(series), "every plotted value is zero"
    return payload


# The network sources that read the dataset store besides their record.
STORE_READERS = frozenset({"technology_costs"})


def _write_doc(out: str, stem: str, doc: dict[str, Any]) -> None:
    """Write `doc` as `<stem>.json` under `out`, the renderer's input."""
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / f"{stem}.json").write_text(json.dumps(doc))


@pytest.mark.parametrize("case", GALLERY_CASES, ids=lambda c: c.name)
def test_case_renders(
    case: GalleryCase,
    stats_fixtures: FixtureStore,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    if case.source in STORE_READERS:
        # a network chart that reads the dataset store as well
        request.getfixturevalue("_restore_installed_settings")
        settings_override(data_dir=str(tmp_path))
        write_demo_store()
    f = stats_fixtures.get(case.fixture)
    spec = render_spec(
        case.source, case.query, f.records, f.networks, case.form, case.facet
    ).model_dump()
    # a constant attribute is float noise, snapped to a flat zero by the source
    payload = _check_spec(spec, zero_ok=case.name == "attribute-line")

    out = os.environ.get("CHART_GALLERY_DIR")
    if out:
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
        _write_doc(out, case.name, doc)


@pytest.mark.parametrize("case", INPUT_CASES, ids=lambda c: c.name)
def test_input_case_renders(case: InputCase, demo_run: Path) -> None:
    """An input case draws the run files of the synthetic demo run, no network."""
    definition = parse_definition(case.source, case.form, case.query, [])
    source = INPUTS[definition.source]
    query = source.query_model.model_validate(definition.query)
    tiles = None if case.bare else SyntheticTileStore()
    spec = source.render(definition.form, query, demo_run, tiles=tiles).model_dump()
    payload = _check_spec(spec)
    assert ("map context" in " ".join(spec["notes"])) is not case.bare
    out = os.environ.get("CHART_GALLERY_DIR")
    if out:
        doc = {
            "case": case.name,
            "source": case.source,
            "form": case.form,
            "networks": [],
            "spec": json.loads(payload),
        }
        _write_doc(out, case.name, doc)


@pytest.mark.parametrize("case", STORE_CASES, ids=lambda c: c.name)
@pytest.mark.usefixtures("_restore_installed_settings")
def test_store_case_renders(case: InputCase, tmp_path: Path) -> None:
    """A store-backed case draws the synthetic dataset store, no run."""
    settings_override(data_dir=str(tmp_path))
    write_demo_store()
    definition = parse_definition(case.source, case.form, case.query, [])
    source = INPUTS[definition.source]
    query = source.query_model.model_validate(definition.query)
    # only a map takes a tile store; a chart of the store's numbers has none
    drawn = (
        source.render(definition.form, query, tmp_path)
        if case.source != "resource_map"
        else source.render(
            definition.form,
            query,
            tmp_path,
            tiles=None if case.bare else SyntheticTileStore(),
        )
    )
    spec = drawn.model_dump()
    payload = _check_spec(spec)
    out = os.environ.get("CHART_GALLERY_DIR")
    if out:
        doc = {
            "case": case.name,
            "source": case.source,
            "form": case.form,
            "networks": [],
            "spec": json.loads(payload),
        }
        _write_doc(out, case.name, doc)


# Collection reads only the manifest YAML: the corpus records are resolved per
# test, so a missing record skips its rows and leaves the ids stable.
_SWEEP = list(itertools.product(SWEEP_CASES, load_manifest().slugs))


@pytest.fixture
def sweep_tiles(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pinned tile build cached under `CHART_SWEEP_TILES`, when set: the
    suite otherwise never asks the tile server."""
    folder = os.environ.get("CHART_SWEEP_TILES")
    if not folder:
        return
    url = str(Settings.model_fields["osm_tiles_url"].default)
    store = osm.DiskTileStore(Path(folder), url)
    monkeypatch.setattr(osm, "default_store", lambda: store)


@pytest.mark.parametrize(
    ("case", "slug"), _SWEEP, ids=[f"{c.name}--{s}" for c, s in _SWEEP]
)
@pytest.mark.usefixtures("sweep_tiles")
def test_sweep_case_renders(
    case: SweepCase, slug: str, corpus_store: CorpusStore
) -> None:
    rec = corpus_store.get(slug)
    spec: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    try:
        spec = render_spec(
            case.source, case.query, [rec.path], [slug], case.form, case.facet
        ).model_dump()
    except DomainError as exc:
        # a refusal is a row of the sheet, not a failure of the sweep
        error = {"type": exc.__class__.__name__, "message": str(exc.detail or exc)}
    except RecordStatsError as exc:
        # the engine's own refusal (a query the record cannot answer), likewise
        error = {"type": exc.__class__.__name__, "message": str(exc)}
    if spec is not None:
        spec = json.loads(_check_spec(spec))

    out = os.environ.get("CHART_GALLERY_DIR")
    if out:
        doc = {
            "case": case.name,
            "source": case.source,
            "form": case.form,
            "networks": [{"id": slug, "name": rec.entry.title}],
            "slug": slug,
            "profile": record_profile(rec.path).model_dump(mode="json"),
            "error": error,
            "spec": spec,
        }
        _write_doc(out, f"{case.name}--{slug}", doc)


# The catalogue sweep: every #412 plot over every corpus record, the definition
# chosen from the record's profile; a plot that does not apply is a skipped row.
_CATALOGUE = list(itertools.product(PLOTS, load_manifest().slugs))


@pytest.mark.parametrize(
    ("plot", "slug"), _CATALOGUE, ids=[f"{p.slug}--{s}" for p, s in _CATALOGUE]
)
@pytest.mark.usefixtures("sweep_tiles")
def test_sweep_catalogue_renders(
    plot: Plot, slug: str, corpus_store: CorpusStore
) -> None:
    rec = corpus_store.get(slug)
    profile = record_profile(rec.path)
    skipped = plot.applies(profile)
    definition = plot.definition(profile, slug) if skipped is None else None
    spec: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    if definition is not None:
        try:
            spec = render_definition(definition, [rec.path], [slug]).model_dump()
        except DomainError as exc:
            error = {"type": exc.__class__.__name__, "message": str(exc.detail or exc)}
        except RecordStatsError as exc:
            error = {"type": exc.__class__.__name__, "message": str(exc)}
    if spec is not None:
        spec = json.loads(_check_spec(spec))

    out = os.environ.get("CHART_GALLERY_DIR")
    if out:
        doc = {
            "case": plot.slug,
            "plot": {"number": plot.number, "name": plot.name},
            "source": plot.source,
            "form": plot.form,
            "networks": [{"id": slug, "name": rec.entry.title}],
            "slug": slug,
            "profile": profile.model_dump(mode="json"),
            "definition": definition.model_dump(mode="json") if definition else None,
            "skipped": skipped,
            "error": error,
            "spec": spec,
        }
        _write_doc(out, f"{plot.slug}--{slug}", doc)


def test_every_source_and_form_has_a_case() -> None:
    """Each `(source, form)` of the compatibility table renders a fixture
    network, the input fixture's run files or the synthetic dataset store."""
    cases: list[GalleryCase | InputCase] = [
        *GALLERY_CASES,
        *INPUT_CASES,
        *STORE_CASES,
    ]
    assert {(c.source, c.form) for c in cases} == {
        (source, form) for source, forms in FORMS.items() for form in forms
    }


def test_form_literals_equal_the_table() -> None:
    assert set(get_args(StatisticsForm)) == set(FORMS["statistics"])
    assert set(get_args(AttributeForm)) == set(FORMS["attribute"])


def test_case_names_are_unique() -> None:
    cases: list[GalleryCase | InputCase] = [
        *GALLERY_CASES,
        *INPUT_CASES,
        *STORE_CASES,
    ]
    names = [c.name for c in cases]
    assert len(names) == len(set(names))


def test_sweep_names_split_cleanly() -> None:
    """`<case>--<slug>` is the sweep's file stem, so neither side carries `--`."""
    names = [c.name for c in SWEEP_CASES] + [p.slug for p in PLOTS]
    assert len(names) == len(set(names))
    assert not [n for n in [*names, *load_manifest().slugs] if "--" in n]
