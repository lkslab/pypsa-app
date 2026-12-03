"""A capped sample of the rows a chart drew, one flat table per data kind."""

from collections.abc import Iterator
from typing import Any

from pypsa_app.backend.schemas.chart_inputs import GeometryData, GridData
from pypsa_app.backend.schemas.charts import (
    ChartData,
    GeoData,
    GraphData,
    SankeyData,
    TableData,
    TreeData,
    TreeNode,
)

SAMPLE_ROWS = 10

type Cell = str | float | None


def _leaves(node: TreeNode, group: str) -> Iterator[list[Cell]]:
    for child in node.children:
        if child.children:
            yield from _leaves(child, child.name)
        else:
            yield [group, child.name, child.value]


def _grid(data: GridData) -> tuple[list[str], list[list[Cell]]]:
    labels = [c.label for c in data.categories] if data.categories else None
    rows: list[list[Cell]] = []
    for j, line in enumerate(data.values):
        for i, v in enumerate(line):
            if v is None:
                continue
            cell: Cell = labels[int(v)] if labels is not None else v
            rows.append([data.x[i], data.y[j], cell])
    return ["x", "y", "value"], rows


def _geometry(data: GeometryData) -> tuple[list[str], list[list[Cell]]]:
    columns = [data.key, *(c for c in (data.value, data.category) if c)]
    rows = [
        [(f.get("properties") or {}).get(c) for c in columns] for f in data.features
    ]
    return columns, rows


def _flat(data: ChartData) -> tuple[list[str], list[list[Cell]]]:
    flat: tuple[list[str], list[list[Cell]]]
    match data:
        case TableData():
            flat = data.columns, data.rows
        case SankeyData():
            links: list[list[Cell]] = [
                [k.source, k.target, k.value, k.carrier] for k in data.links
            ]
            flat = ["source", "target", "value", "carrier"], links
        case TreeData():
            flat = ["group", "name", "value"], list(_leaves(data.root, data.root.name))
        case GraphData():
            flat = ["name", "kind", "id"], [[n.name, n.kind, n.id] for n in data.nodes]
        case GeoData():
            slices: list[list[Cell]] = [
                [p.bus, s.carrier, s.value] for p in data.pies for s in p.slices
            ]
            flat = ["bus", "carrier", "value"], slices
        case GridData():
            flat = _grid(data)
        case GeometryData():
            flat = _geometry(data)
    return flat


def row_sample(data: ChartData, cap: int = SAMPLE_ROWS) -> dict[str, Any]:
    """The first `cap` rows of the chart's data as one flat table, with the
    row count before the cut.
    """
    columns, rows = _flat(data)
    return {"columns": columns, "rows": rows[:cap], "total": len(rows)}
