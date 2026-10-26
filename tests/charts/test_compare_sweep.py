"""The comparison sweep: every comparison plot over every scenario set.

Each set is a list of networks compared in the catalogue's order: the
synthetic sector network at ten and at two CO2 prices, the same network as a
2030-2050 pathway, and pairs and groups of corpus records when the corpus is
built. `CHART_SWEEP_COMPARE_SETS` names a YAML file of further sets (`name:
[record paths]`), read-only, for real runs. With `CHART_GALLERY_DIR` set each
render is written as `<plot>--set-<name>.json`, the sheet's input; a plot that
does not apply is a skipped row, a refusal an error row.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.charts.comparisons import (
    COMPARE_PLOTS,
    ComparePlot,
    comparisons,
    order_networks,
)
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.networks.store import network_name
from recordstats.errors import RecordStatsError
from tests.charts.test_gallery import _check_spec, _write_doc
from tests.statistics.scenarios import CO2_PRICES, HORIZONS

if TYPE_CHECKING:
    from tests.corpus.store import CorpusStore
    from tests.statistics.fixtures import FixtureStore

# A comparison plot's sheet number: past the catalogue's, so the two never
# share a section.
SHEET_OFFSET = 100


@dataclass(frozen=True)
class Member:
    """One network of a set: its record, the id the chart names it by and its
    display name."""

    record: Path
    id: str
    name: str


@dataclass(frozen=True)
class CompareSet:
    """A named set of networks, resolved per test so a missing corpus skips it."""

    name: str
    kind: str
    spec: tuple[Any, ...]


_SETS = (
    CompareSet("synthetic-10", "fixture", ("scenarios", None)),
    CompareSet("synthetic-2", "fixture", ("scenarios", (0, 6))),
    CompareSet("pathway-3", "fixture", ("horizons", None)),
    CompareSet("eur-pair", "corpus", ("eur-sector-2030", "eur-validation-24")),
    CompareSet(
        "earth-regions",
        "corpus",
        (
            "earth-cn-50-3h",
            "earth-in-50-8h-2050",
            "earth-mea-18-3h",
            "earth-tutorial-ng-bj",
        ),
    ),
    CompareSet("unsolved-pair", "corpus", ("eur-sector-2030", "eur-composed-2030")),
)


def _real_sets() -> list[CompareSet]:
    path = os.environ.get("CHART_SWEEP_COMPARE_SETS")
    if not path or not Path(path).is_file():
        return []
    sets = yaml.safe_load(Path(path).read_text()) or {}
    return [CompareSet(str(k), "paths", tuple(v)) for k, v in sets.items()]


ALL_SETS = [*_SETS, *_real_sets()]
_CASES = [(plot, s) for s in ALL_SETS for plot in COMPARE_PLOTS]


def _members(
    sweep: CompareSet, stats_fixtures: FixtureStore, corpus_store: CorpusStore
) -> list[Member]:
    if sweep.kind == "fixture":
        name, pick = sweep.spec
        fixture = stats_fixtures.get(name)
        labels = (
            [f"CO2 {p} EUR/t" for p in CO2_PRICES]
            if name == "scenarios"
            else [str(h) for h, _ in HORIZONS]
        )
        members = [
            Member(m.record, m.id, label)
            for m, label in zip(fixture.members, labels, strict=True)
        ]
        return members if pick is None else [members[i] for i in pick]
    if sweep.kind == "corpus":
        records = [corpus_store.get(slug) for slug in sweep.spec]
        return [
            Member(r.path, s, r.entry.title)
            for r, s in zip(records, sweep.spec, strict=True)
        ]
    return [Member(Path(p), str(p), network_name(Path(p), str(p))) for p in sweep.spec]


@pytest.mark.parametrize(
    ("plot", "sweep"), _CASES, ids=[f"{p.slug}--set-{s.name}" for p, s in _CASES]
)
def test_sweep_compare_renders(
    plot: ComparePlot,
    sweep: CompareSet,
    stats_fixtures: FixtureStore,
    corpus_store: CorpusStore,
) -> None:
    members = _members(sweep, stats_fixtures, corpus_store)
    profiles = [record_profile(m.record) for m in members]
    order = order_networks(profiles, [m.id for m in members])
    members = [members[i] for i in order]
    profiles = [profiles[i] for i in order]
    (entry,) = [
        e for e in comparisons(profiles, [m.id for m in members]) if e.plot is plot
    ]
    spec: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    if entry.definition is not None:
        try:
            spec = render_definition(
                entry.definition, [m.record for m in members], [m.id for m in members]
            ).model_dump()
        except DomainError as exc:
            error = {"type": exc.__class__.__name__, "message": str(exc.detail or exc)}
        except RecordStatsError as exc:
            error = {"type": exc.__class__.__name__, "message": str(exc)}
    if spec is not None:
        _check_spec(spec)

    out = os.environ.get("CHART_GALLERY_DIR")
    if out:
        doc = {
            "case": plot.slug,
            "plot": {
                "number": SHEET_OFFSET + plot.number,
                "name": f"C{plot.number} {plot.name}",
            },
            "source": "compare",
            "form": plot.form,
            "networks": [{"id": m.id, "name": m.name} for m in members],
            "slug": f"set-{sweep.name}",
            "profile": None,
            "definition": entry.definition.model_dump(mode="json")
            if entry.definition
            else None,
            "skipped": entry.skipped,
            "error": error,
            "spec": spec,
        }
        _write_doc(out, f"{plot.slug}--set-{sweep.name}", doc)
