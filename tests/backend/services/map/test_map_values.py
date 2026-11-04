"""`network_source_values` serves statistics and attributes in one shape.

The statistic half is checked against the engine's own frame on the eur validator,
member for member. The refusals and the unsolved and non-timestamp edges run on
small hand-built records.
"""

# `result.values` is the response's `values` field, not a DataFrame's.
# ruff: noqa: PD011

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.map.carriers import (
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.services.map.catalog import (
    BRANCH_COMPONENTS,
    EXCLUDED_METRICS,
    metric_targets,
    statistic_entries,
    statistic_query,
)
from pypsa_app.backend.services.map.values import (
    network_source_values,
    parse_source,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    METRICS,
    ComponentNotFoundError,
    compute_statistics,
    open_record,
)
from tests.helpers.networks import dispatch_network, solved
from tests.recordstats.fixtures import FixtureStore

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.schemas.network import MapTarget


@pytest.fixture(scope="module")
def record(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    store = FixtureStore(tmp_path_factory.mktemp("map-values"))
    yield store.get("eur_validator").records[0]
    store.close()


def _listed(record: Path) -> list[tuple[MapTarget, str]]:
    with open_record(record) as reader:
        resolved = resolve_carrier(reader, "AC")
        assert resolved is not None
        return [
            (target, entry.name)
            for target in ("bus", "branch")
            for entry in statistic_entries(reader, target, resolved)
        ]


def _engine(
    record: Path,
    metric: str,
    target: MapTarget,
    *,
    step: str | None = None,
    start: Any = None,
    end: Any = None,
) -> tuple[pd.DataFrame, list[str]]:
    """The engine's frame collapsed and filtered by the map's rules, with its steps."""
    with open_record(record) as reader:
        query = statistic_query(
            metric,
            target,
            "AC",
            step=step,  # type: ignore[arg-type]
            start=start,
            end=end,
            is_datetime=reader.snapshot_is_timestamp,
        )
        dropped = transmission_carriers(reader, "AC")
        drawn = reader.transmission_branches("AC")[["component", "name"]]
    frame = compute_statistics(query, [record]).frame
    keys = ["bus", "carrier"] if target == "bus" else ["component", "name"]
    if target == "bus":
        frame = frame[~frame["carrier"].isin(dropped)]
    else:
        frame = frame.merge(drawn.drop_duplicates(), on=["component", "name"])
    by = [*keys, *(["step"] if "step" in frame.columns else [])]
    agg = "sum" if METRICS[metric].additive else "mean"
    return frame.groupby(by)["value"].agg(agg).reset_index(), keys


def _assert_equals_engine(
    record: Path,
    metric: str,
    target: MapTarget,
    **window: Any,
) -> None:
    body = network_source_values(
        record,
        "AC",
        target,
        f"s:{metric}",
        **{"step": None, "start": None, "end": None, **window},
    )
    expected, keys = _engine(
        record, metric, target, **{k: v for k, v in window.items() if v is not None}
    )
    if target == "bus":
        assert body.carrier is not None
        assert body.component is None
        actual = list(zip(body.members, body.carrier, strict=True))
    else:
        assert body.component is not None
        assert body.carrier is None
        actual = list(zip(body.component, body.members, strict=True))
    assert actual == sorted(actual)
    assert set(actual) == set(zip(*(expected[k] for k in keys), strict=True))
    by_step = "step" in expected.columns
    engine_steps = sorted(expected["step"].unique()) if by_step else [None]
    if body.steps is None:
        assert len(body.values) == 1
    else:
        assert len(engine_steps) == len(body.steps.start) == len(body.values)
    lookup = {
        (*key, step): value
        for *key, step, value in (
            (*(row[k] for k in keys), row["step"] if by_step else None, row["value"])
            for _, row in expected.iterrows()
        )
    }
    for k, engine_step in enumerate(engine_steps):
        for member, value in zip(actual, body.values[k], strict=True):
            want = lookup.get((*member, engine_step), 0.0)
            if pd.isna(want):
                assert value is None, (metric, member)
            else:
                assert value == pytest.approx(want, rel=1e-9, abs=1e-6), (
                    metric,
                    member,
                )


PAIRS: list[tuple[MapTarget, str]] = [
    (target, metric)
    for target in ("bus", "branch")
    for metric in METRICS
    if metric not in EXCLUDED_METRICS and target in metric_targets(metric)
]


def test_the_listed_statistics_are_the_solved_record_rule(record: Path) -> None:
    assert sorted(_listed(record)) == sorted(PAIRS)
    assert {t for t, _ in PAIRS} == {"bus", "branch"}


@pytest.mark.parametrize(
    ("target", "metric"), PAIRS, ids=[f"{t}-{m}" for t, m in PAIRS]
)
def test_every_listed_statistic_equals_the_engine(
    record: Path, target: MapTarget, metric: str
) -> None:
    _assert_equals_engine(record, metric, target)


def test_the_bus_side_has_no_transmission_carriers_and_the_branch_side_is_drawn(
    tmp_path: Path,
) -> None:
    path = tmp_path / "transmission"
    write_network_record(solved(dispatch_network()), path)

    bus = network_source_values(
        path, "AC", "bus", "s:energy_balance", step=None, start=None, end=None
    )
    branch = network_source_values(
        path, "AC", "branch", "s:transmission", step=None, start=None, end=None
    )
    with open_record(path) as reader:
        dropped = set(transmission_carriers(reader, "AC"))
        drawn = reader.transmission_branches("AC")

    assert {"DC"} <= dropped
    assert bus.carrier is not None
    assert not set(bus.carrier) & dropped
    assert branch.component is not None
    assert set(zip(branch.component, branch.members, strict=True)) == set(
        zip(drawn["component"], drawn["name"], strict=True)
    )
    assert {"Line", "Link"} <= set(branch.component)


def test_a_static_statistic_is_one_row_and_no_steps(record: Path) -> None:
    body = network_source_values(
        record,
        "AC",
        "bus",
        "s:installed_capacity",
        step="M",
        start=None,
        end=None,
    )

    assert body.steps is None
    assert body.time_varying is False
    assert len(body.values) == 1
    assert body.unit == "MW"
    assert body.signed is False


@pytest.mark.parametrize(
    ("target", "metric"), [("bus", "energy_balance"), ("branch", "transmission")]
)
@pytest.mark.parametrize(
    ("step", "windowed"),
    [("all", False), ("M", False), ("snapshot", False), ("D", True), ("W", True)],
)
def test_stepped_statistics_equal_the_engine(
    record: Path, target: MapTarget, metric: str, step: str, *, windowed: bool
) -> None:
    start = end = None
    if windowed:
        with open_record(record) as reader:
            stamps = sorted(pd.to_datetime(reader.snapshots()))
        start = stamps[len(stamps) // 4].to_pydatetime()
        end = stamps[min(len(stamps) - 1, len(stamps) // 4 + 24 * 10)].to_pydatetime()

    _assert_equals_engine(
        record,
        metric,
        target,
        step=None if step == "all" else step,
        start=start,
        end=end,
    )
    body = network_source_values(
        record,
        "AC",
        target,
        f"s:{metric}",
        step=step,
        start=start,
        end=end,  # type: ignore[arg-type]
    )
    assert body.time_varying is True
    assert body.steps is not None
    assert len(body.steps.start) == len(body.steps.weight) == len(body.values)
    assert body.members


@pytest.mark.parametrize(
    ("target", "metric"),
    [
        ("bus", "transmission"),
        ("bus", "prices"),
        ("branch", "prices"),
        ("bus", "overnight_cost"),
        ("bus", "system_cost"),
        ("branch", "system_cost"),
        ("bus", "nonesuch"),
    ],
)
def test_an_unlisted_statistic_is_not_found(
    record: Path, target: MapTarget, metric: str
) -> None:
    with pytest.raises(
        NotFoundError, match=f"statistic '{metric}' is not a map source"
    ):
        network_source_values(
            record, "AC", target, f"s:{metric}", step=None, start=None, end=None
        )


def test_an_unsolved_record_refuses_results_and_serves_installed_capacity(
    tmp_path: Path,
) -> None:
    path = tmp_path / "unsolved"
    write_network_record(dispatch_network(), path)

    with pytest.raises(NotFoundError):
        network_source_values(
            path, None, "bus", "s:optimal_capacity", step=None, start=None, end=None
        )
    body = network_source_values(
        path, None, "bus", "s:installed_capacity", step=None, start=None, end=None
    )

    assert body.members
    assert any(v for v in body.values[0])


def test_a_record_with_no_bus_carrier_answers_nothing(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    path = tmp_path / "empty"
    write_network_record(n, path)

    body = network_source_values(
        path, None, "bus", "s:installed_capacity", step="M", start=None, end=None
    )

    assert body.members == []
    assert body.values == [[]]
    assert body.steps is None


def test_a_non_timestamp_axis_coerces_the_step_to_one_bucket_per_snapshot(
    tmp_path: Path,
) -> None:
    path = tmp_path / "positional"
    write_network_record(solved(dispatch_network(snapshots=pd.RangeIndex(6))), path)

    body = network_source_values(
        path, None, "bus", "s:energy_balance", step="M", start=None, end=None
    )

    assert body.steps is not None
    assert body.steps.start == [str(i) for i in range(6)]
    assert len(body.values) == 6


# --- attributes -----------------------------------------------------------


def test_an_attribute_serves_the_same_shape(tmp_path: Path) -> None:
    path = tmp_path / "attr"
    write_network_record(solved(dispatch_network()), path)

    bus = network_source_values(
        path, None, "bus", "a:Bus.marginal_price", step="snapshot", start=None, end=None
    )
    line = network_source_values(
        path, None, "branch", "a:Line.s_nom", step=None, start=None, end=None
    )

    assert bus.component is None
    assert bus.carrier is None
    assert bus.steps is not None
    assert len(bus.values) == len(bus.steps.start) == 6
    assert line.steps is None
    assert line.component == ["Line"] * len(line.members)
    assert len(line.values) == 1
    assert line.unit == "MVA"
    assert line.signed is False


def test_a_categorical_attribute_is_unprocessable(tmp_path: Path) -> None:
    path = tmp_path / "cat"
    write_network_record(solved(dispatch_network()), path)

    with pytest.raises(UnprocessableError, match="categorical"):
        network_source_values(
            path, None, "bus", "a:Bus.control", step=None, start=None, end=None
        )


def test_an_attribute_of_the_wrong_target_is_a_component_error(tmp_path: Path) -> None:
    path = tmp_path / "wrong"
    write_network_record(solved(dispatch_network()), path)

    for target, source in (("bus", "a:Line.s_nom"), ("branch", "a:Bus.v_nom")):
        with pytest.raises(ComponentNotFoundError):
            network_source_values(
                path,
                None,
                target,
                source,
                step=None,
                start=None,
                end=None,  # type: ignore[arg-type]
            )
    assert "Line" in BRANCH_COMPONENTS


# --- source parsing -------------------------------------------------------


def test_parse_source_splits_on_the_first_dot() -> None:
    assert parse_source("s:installed_capacity") == ("statistic", "installed_capacity")
    assert parse_source("a:Bus.v_nom") == ("attribute", "Bus", "v_nom")
    assert parse_source("a:Link.a.b") == ("attribute", "Link", "a.b")


@pytest.mark.parametrize("text", ["x:foo", "foo", "a:Bus", "s:", "a:.x", "a:Bus."])
def test_parse_source_refuses_anything_else(text: str) -> None:
    with pytest.raises(UnprocessableError, match="source must be"):
        parse_source(text)
