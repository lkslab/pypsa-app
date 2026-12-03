"""row_sample: every data kind as one flat table, cut to the first rows."""

from typing import Any

from pypsa_app.backend.schemas.chart_inputs import (
    GeometryData,
    GridCategory,
    GridData,
)
from pypsa_app.backend.schemas.charts import (
    Encoding,
    GeoData,
    GeoPie,
    GraphData,
    GraphNode,
    PieSlice,
    SankeyData,
    SankeyLink,
    SankeyNode,
    TableData,
    TreeData,
    TreeNode,
)
from pypsa_app.backend.services.charts.sample import SAMPLE_ROWS, row_sample


def _grid(**overrides: Any) -> GridData:
    fields: dict[str, Any] = {
        "x": [0.0, 1.0],
        "y": [0.0, 1.0],
        "values": [[None, 1.0], [2.0, 3.0]],
        "name": "t2m",
        "factor": 1,
        "bbox": (0, 0, 1, 1),
        **overrides,
    }
    return GridData(**fields)


def test_a_table_is_its_own_columns_and_rows() -> None:
    data = TableData(
        columns=["a", "b"], rows=[["x", 1.0], ["y", None]], encoding=Encoding()
    )
    assert row_sample(data) == {
        "columns": ["a", "b"],
        "rows": [["x", 1.0], ["y", None]],
        "total": 2,
    }


def test_a_long_table_is_cut_to_the_cap_with_the_full_total() -> None:
    rows: list[list[str | float | None]] = [[str(i), float(i)] for i in range(25)]
    data = TableData(columns=["a", "b"], rows=rows, encoding=Encoding())
    sample = row_sample(data)
    assert sample["rows"] == rows[:SAMPLE_ROWS]
    assert len(sample["rows"]) == 10
    assert sample["total"] == 25
    assert len(row_sample(data, cap=3)["rows"]) == 3


def test_an_empty_payload_has_no_rows() -> None:
    data = TableData(columns=["a"], rows=[], encoding=Encoding())
    assert row_sample(data) == {"columns": ["a"], "rows": [], "total": 0}


def test_sankey_rows_are_its_links() -> None:
    data = SankeyData(
        nodes=[SankeyNode(name="a", dimension="carrier", id="a")],
        links=[SankeyLink(source="a", target="b", value=2.0, carrier="gas")],
    )
    assert row_sample(data) == {
        "columns": ["source", "target", "value", "carrier"],
        "rows": [["a", "b", 2.0, "gas"]],
        "total": 1,
    }


def test_tree_rows_are_its_leaves_depth_first() -> None:
    leaf = TreeNode(name="wind", dimension="carrier", value=1.5)
    other = TreeNode(name="gas", dimension="carrier", value=-2.0)
    root = TreeNode(
        name="root",
        dimension="root",
        children=[
            TreeNode(name="gen", dimension="group", children=[leaf, other]),
        ],
    )
    assert row_sample(TreeData(root=root)) == {
        "columns": ["group", "name", "value"],
        "rows": [["gen", "wind", 1.5], ["gen", "gas", -2.0]],
        "total": 2,
    }


def test_graph_rows_are_its_nodes() -> None:
    node = GraphNode(name="b1", kind="bus", dimension="carrier", id="AC", x=0.0, y=0.0)
    assert row_sample(GraphData(nodes=[node], edges=[])) == {
        "columns": ["name", "kind", "id"],
        "rows": [["b1", "bus", "AC"]],
        "total": 1,
    }


def test_geo_rows_are_one_per_pie_slice() -> None:
    pie = GeoPie(
        bus="b1",
        lon=0.0,
        lat=0.0,
        slices=[
            PieSlice(carrier="wind", value=1.0),
            PieSlice(carrier="gas", value=2.0),
        ],
    )
    assert row_sample(GeoData(pies=[pie])) == {
        "columns": ["bus", "carrier", "value"],
        "rows": [["b1", "wind", 1.0], ["b1", "gas", 2.0]],
        "total": 2,
    }


def test_grid_rows_skip_null_cells() -> None:
    assert row_sample(_grid()) == {
        "columns": ["x", "y", "value"],
        "rows": [[1.0, 0.0, 1.0], [0.0, 1.0, 2.0], [1.0, 1.0, 3.0]],
        "total": 3,
    }


def test_a_classed_grid_shows_the_class_label() -> None:
    categories = [
        GridCategory(label="low", color=None),
        GridCategory(label="high", color=None),
    ]
    data = _grid(categories=categories, values=[[None, 1.0], [0.0, 1.0]])
    assert row_sample(data)["rows"][0] == [1.0, 0.0, "high"]


def test_geometry_rows_are_one_per_feature() -> None:
    features = [
        {
            "type": "Feature",
            "geometry": None,
            "properties": {"k": "a", "v": 1, "c": "x"},
        },
        {"type": "Feature", "geometry": None, "properties": {"k": "b"}},
    ]
    data = GeometryData(
        geometry="point",
        features=features,
        value="v",
        category="c",
        name="sites",
        key="k",
        bbox=(0, 0, 1, 1),
    )
    assert row_sample(data) == {
        "columns": ["k", "v", "c"],
        "rows": [["a", 1, "x"], ["b", None, None]],
        "total": 2,
    }
