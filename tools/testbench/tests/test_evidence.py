"""Tests for figure digests and the scenario recorder wrapper."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from testbench.config import BenchConfig
from testbench.evals.evidence import ScenarioRecordError, figure_digest, record_scenario

if TYPE_CHECKING:
    from pathlib import Path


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


def _recorder_script(tmp_path: Path, *, exit_code: int = 0) -> Path:
    script = tmp_path / "recorder.sh"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "DATA_DIR=$DATA_DIR" > "{tmp_path}/recorder.out"\n'
        f'echo "$@" >> "{tmp_path}/recorder.out"\n'
        "echo Recorded\n"
        f"exit {exit_code}\n"
    )
    script.chmod(0o755)
    return script


def test_record_scenario_runs_the_recorder_against_the_batch_data_dir(
    tmp_path: Path,
) -> None:
    script = _recorder_script(tmp_path)
    config = BenchConfig(scenario_record_command=str(script), app_repo=tmp_path)
    project_id = uuid4()

    output = record_scenario(
        config,
        data_dir=tmp_path / "app",
        project_id=project_id,
        name="b-concept-merit",
        dest=tmp_path / "scenario",
        title="b-concept-merit",
    )

    assert output == "Recorded"
    lines = (tmp_path / "recorder.out").read_text().splitlines()
    assert lines[0] == f"DATA_DIR={tmp_path / 'app'}"
    assert lines[1].split() == [
        "record",
        str(project_id),
        "b-concept-merit",
        "--dest",
        str(tmp_path / "scenario"),
        "--title",
        "b-concept-merit",
        "--open",
        "/projects/{project}",
        "--force",
    ]


def test_record_scenario_raises_with_the_exit_code_on_failure(tmp_path: Path) -> None:
    script = _recorder_script(tmp_path, exit_code=3)
    config = BenchConfig(scenario_record_command=str(script), app_repo=tmp_path)
    with pytest.raises(ScenarioRecordError, match="exited 3"):
        record_scenario(
            config,
            data_dir=tmp_path,
            project_id=uuid4(),
            name="n",
            dest=tmp_path / "s",
            title="n",
        )


def test_record_scenario_raises_when_the_command_is_missing(tmp_path: Path) -> None:
    config = BenchConfig(
        scenario_record_command=str(tmp_path / "nope"), app_repo=tmp_path
    )
    with pytest.raises(ScenarioRecordError, match="did not run"):
        record_scenario(
            config,
            data_dir=tmp_path,
            project_id=uuid4(),
            name="n",
            dest=tmp_path,
            title="n",
        )
