"""Evidence helpers: figure digests for the review, scenario records of a
finished interview.

A figure bundle's `figure.json` is an ECharts option (plus datasets); the
review never reads the option itself, only the digest: how many series,
their names and types, how many points, the value range, and whether the
chart is empty.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID

    from testbench.config import BenchConfig


class SeriesDigest(BaseModel):
    name: str
    type: str
    points: int
    min: float | None
    max: float | None


class FigureDigest(BaseModel):
    """What a chart contains, without its data."""

    series: list[SeriesDigest]
    points: int
    empty: bool
    x_axis: str | None
    y_axis: str | None


def _numbers(value: Any) -> list[float]:
    """Every finite number under `value` (a point, a list of points, a dict
    with a `value`), ignoring the rest."""
    if isinstance(value, bool):
        return []
    if isinstance(value, int | float):
        return [float(value)]
    if isinstance(value, list):
        out: list[float] = []
        for item in value:
            out.extend(_numbers(item))
        return out
    if isinstance(value, dict) and "value" in value:
        return _numbers(value["value"])
    return []


def _axis_name(axis: Any) -> str | None:
    if isinstance(axis, list):
        axis = axis[0] if axis else None
    if isinstance(axis, dict):
        name = axis.get("name")
        return str(name) if name else None
    return None


def _dataset_rows(figure: dict[str, Any]) -> dict[str, tuple[list[str], list[Any]]]:
    """The figure's datasets as id -> (columns, rows). The app stores them as
    a dict of `{columns, rows}` tables; a list of ECharts `{id, source}`
    entries (header row first) is read too."""
    datasets = figure.get("datasets") or {}
    out: dict[str, tuple[list[str], list[Any]]] = {}
    if isinstance(datasets, dict):
        for dataset_id, table in datasets.items():
            if isinstance(table, dict):
                columns = [str(c) for c in table.get("columns") or []]
                out[str(dataset_id)] = (columns, list(table.get("rows") or []))
    elif isinstance(datasets, list):
        for index, entry in enumerate(datasets):
            if not isinstance(entry, dict):
                continue
            source = entry.get("source") or []
            header = (
                [str(c) for c in source[0]]
                if source and isinstance(source[0], list)
                else []
            )
            rows = source[1:] if header else list(source)
            out[str(entry.get("id", index))] = (header, rows)
    return out


def _series_values(
    entry: dict[str, Any], datasets: dict[str, tuple[list[str], list[Any]]]
) -> tuple[int, list[float]]:
    """How many points a series has and its numeric values: inline `data`,
    or the y column(s) its `encode` names in the dataset it references."""
    data = entry.get("data")
    if isinstance(data, list):
        return len(data), _numbers(data)
    dataset_id = entry.get("datasetId")
    if dataset_id is None and entry.get("datasetIndex") is not None:
        keys = list(datasets)
        index = int(entry["datasetIndex"])
        dataset_id = keys[index] if 0 <= index < len(keys) else None
    if dataset_id is None and len(datasets) == 1:
        dataset_id = next(iter(datasets))
    table = datasets.get(str(dataset_id)) if dataset_id is not None else None
    if table is None:
        return 0, []
    columns, rows = table
    encode = entry.get("encode") or {}
    wanted = encode.get("y", encode.get("value"))
    names = [wanted] if isinstance(wanted, str | int) else list(wanted or [])
    values: list[float] = []
    for name in names:
        column = (
            columns.index(name) if isinstance(name, str) and name in columns else name
        )
        if not isinstance(column, int):
            continue
        for row in rows:
            if isinstance(row, list) and column < len(row):
                values.extend(_numbers(row[column]))
    if not names:
        values = _numbers(rows)
    return len(rows), values


def figure_digest(figure: dict[str, Any]) -> FigureDigest:
    """Digest one `figure.json` (an app figure bundle's ECharts option)."""
    option = figure.get("option") or {}
    raw_series = option.get("series") or []
    if isinstance(raw_series, dict):
        raw_series = [raw_series]
    datasets = _dataset_rows(figure)
    series: list[SeriesDigest] = []
    total = 0
    for entry in raw_series:
        if not isinstance(entry, dict):
            continue
        points, values = _series_values(entry, datasets)
        total += points
        series.append(
            SeriesDigest(
                name=str(entry.get("name", "")),
                type=str(entry.get("type", "")),
                points=points,
                min=min(values) if values else None,
                max=max(values) if values else None,
            )
        )
    dataset_rows = sum(len(rows) for _columns, rows in datasets.values())
    return FigureDigest(
        series=series,
        points=total,
        empty=total == 0 and dataset_rows == 0,
        x_axis=_axis_name(option.get("xAxis")),
        y_axis=_axis_name(option.get("yAxis")),
    )


class ScenarioRecordError(Exception):
    """`python -m pypsa_app.scenarios record` failed; carries its output."""


def record_scenario(  # noqa: PLR0913 - each argument is one recorder flag
    config: BenchConfig,
    *,
    data_dir: Path,
    project_id: UUID,
    name: str,
    dest: Path,
    title: str,
    open_path: str = "/projects/{project}",
    timeout: float = 600,
) -> str:
    """Freeze the interview's project as a scenario under `dest`, through the
    app's own recorder run against the batch's data dir (the server may keep
    running). Returns the recorder's output."""
    argv = [
        *shlex.split(config.scenario_record_command),
        "record",
        str(project_id),
        name,
        "--dest",
        str(dest),
        "--title",
        title,
        "--open",
        open_path,
        "--force",
    ]
    env = os.environ.copy()
    env["DATA_DIR"] = str(data_dir)
    try:
        completed = subprocess.run(  # noqa: S603 - the configured recorder command, by design
            argv,
            cwd=config.app_repo_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"scenario record did not run: {exc}"
        raise ScenarioRecordError(msg) from exc
    if completed.returncode != 0:
        msg = (
            f"scenario record exited {completed.returncode}: {completed.stderr.strip()}"
        )
        raise ScenarioRecordError(msg)
    return completed.stdout.strip()
