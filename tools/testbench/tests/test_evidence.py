"""Tests for figure digests."""

from __future__ import annotations

import json
import random
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from testbench.client import AppClient
from testbench.evals.evidence import figure_digest
from testbench.evals.grading import observe
from testbench.evals.interview import Interview
from testbench.evals.personas import Persona
from tests.fake_app import FakeApp, FakeTurn, chart_part, chart_ref_part
from tests.test_interview import _config, _scripted_sim

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.evals.outcome import Outcome


def test_figure_digest_reads_series_points_ranges_and_axes() -> None:
    figure = {
        "version": 1,
        "option": {
            "xAxis": {"name": "hour"},
            "yAxis": [{"name": "MW"}],
            "series": [
                {"name": "solar", "type": "bar", "data": [0, 2.5, {"value": 7}]},
                {"name": "wind", "type": "line", "data": [[0, 1], [1, 3]]},
            ],
        },
        "datasets": [],
        "height": 300,
    }
    digest = figure_digest(figure)
    assert [s.name for s in digest.series] == ["solar", "wind"]
    assert digest.series[0].points == 3
    assert digest.series[0].min == 0
    assert digest.series[0].max == 7
    assert digest.series[1].max == 3
    assert digest.points == 5
    assert digest.empty is False
    assert digest.x_axis == "hour"
    assert digest.y_axis == "MW"


def test_figure_digest_flags_an_empty_chart() -> None:
    digest = figure_digest({"option": {"series": [{"name": "x", "data": []}]}})
    assert digest.empty is True
    assert digest.points == 0
    assert figure_digest({}).empty is True


def test_figure_digest_reads_the_apps_dataset_tables_through_encode() -> None:
    figure = {
        "option": {
            "dataset": [{"id": "curve0"}, {"id": "point0"}],
            "series": [
                {
                    "type": "line",
                    "name": "running cost",
                    "datasetId": "curve0",
                    "encode": {"x": "x", "y": "price"},
                },
                {
                    "type": "scatter",
                    "name": "clearing",
                    "datasetId": "point0",
                    "encode": {"x": "x", "y": "y"},
                },
            ],
        },
        "datasets": {
            "curve0": {
                "columns": ["x", "price"],
                "rows": [[0, 10], [2000, 25], [5000, 55]],
            },
            "point0": {"columns": ["x", "y"], "rows": [[4000, 55]]},
        },
    }
    digest = figure_digest(figure)
    assert digest.empty is False
    assert digest.points == 4
    assert digest.series[0].points == 3
    assert digest.series[0].min == 10
    assert digest.series[0].max == 55
    assert digest.series[1].max == 55


def test_figure_digest_reads_an_echarts_source_list_with_a_header_row() -> None:
    figure = {
        "option": {"series": {"type": "bar", "encode": {"x": "k", "y": "v"}}},
        "datasets": [{"source": [["k", "v"], [1, 2], [3, 4]]}],
    }
    digest = figure_digest(figure)
    assert digest.empty is False
    assert digest.series[0].points == 2
    assert digest.series[0].max == 4


def _persona() -> Persona:
    return Persona.model_validate(
        {
            "kind": "study",
            "topic": "capacity-expansion",
            "country": "FR",
            "situation": "You plan the grid.",
            "opener": "Hi",
            "hidden_details": ["detail one"],
        }
    )


async def _interviewed(
    fake: FakeApp, turns: list[FakeTurn], tmp_path: Path
) -> tuple[Interview, Outcome, UUID]:
    config = _config(max_turns=len(turns))
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, turns)
    interview = Interview(
        _persona(),
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["hello"] * len(turns)),
        config,
        batch="batch",
        rng=random.Random(0),
        until="results",
        log=lambda _msg: None,
    )
    outcome = await interview.run()
    await interview.save_evidence(tmp_path)
    return interview, outcome, session_id


def _report(fake: FakeApp, name: str, markdown: str) -> str:
    report_id = uuid4()
    fake.reports[report_id] = {"id": str(report_id), "name": name, "markdown": markdown}
    return str(report_id)


async def test_linked_reports_are_joined_in_first_seen_order(tmp_path: Path) -> None:
    fake = FakeApp()
    first, second = _report(fake, "Alpha", "a body"), _report(fake, "Beta", "b body")
    turns = [
        FakeTurn(text="t1", report_ids=[first]),
        FakeTurn(text="t2", report_ids=[second, first]),
    ]
    _, outcome, _ = await _interviewed(fake, turns, tmp_path)
    assert outcome.report_ids == [first, second]
    assert (tmp_path / "project_report.md").read_text() == (
        "## Alpha\n\na body\n\n## Beta\n\nb body\n"
    )


async def test_no_linked_report_writes_no_file_and_observes_no_report(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    _, outcome, _ = await _interviewed(fake, [FakeTurn(text="t1")], tmp_path)
    assert outcome.report_ids == []
    assert not (tmp_path / "project_report.md").exists()
    assert observe(outcome, tmp_path, None).report is False


async def test_a_chart_part_lands_as_a_figure_whose_kind_grading_reads(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    turns = [FakeTurn(text="t1", charts=[chart_part(title="Dispatch")])]
    _, outcome, _ = await _interviewed(fake, turns, tmp_path)
    figure = tmp_path / "figures" / "chart-0"
    assert json.loads((figure / "meta.json").read_text()) == {
        "kind": "dispatch",
        "title": "Dispatch",
    }
    assert json.loads((figure / "figure.json").read_text())["source"] == "dispatch"
    observed = observe(outcome, tmp_path, None)
    assert observed.chart_kinds == ["dispatch"]
    assert observed.charts == 1
    assert outcome.charts == 1


async def test_a_chart_ref_resolves_from_its_board_and_an_unknown_one_is_skipped(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    turns = [
        FakeTurn(
            text="t1",
            charts=[chart_ref_part("e1", title="Map"), chart_ref_part("gone")],
        )
    ]
    fake.set_board("network", "network.nc", [("e1", "capacity_map", "Map")])
    await _interviewed(fake, turns, tmp_path)
    meta = json.loads((tmp_path / "figures" / "e1" / "meta.json").read_text())
    assert meta == {"kind": "capacity_map", "title": "Map"}
    assert not (tmp_path / "figures" / "gone").exists()


async def test_a_study_writes_specs_and_bundle_artifacts(tmp_path: Path) -> None:
    fake = FakeApp()
    config = _config(max_turns=1)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="t1")])
    fake.studies[session_id] = {"stage": "pre-bundle", "specs": {"topic": "x"}}
    interview = Interview(
        _persona(),
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["hello"]),
        config,
        batch="batch",
        rng=random.Random(0),
        until="results",
        log=lambda _msg: None,
    )
    await interview.run()
    await interview.save_evidence(tmp_path)
    assert (tmp_path / "artifacts" / "specs.yaml").read_text() == "topic: x\n"
    assert not (tmp_path / "artifacts" / "bundle.yaml").exists()
