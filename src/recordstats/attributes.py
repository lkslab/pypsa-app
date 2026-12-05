"""Resolving and reading one attribute of a component type.

An attribute is one column of a component: a static frame column, a
manifest-declared input attribute (static or time-varying), or a numeric output
attribute the record holds. The pypsa registry is read for static metadata only,
never a network built from the record.

Functions over a `RecordReader`, whose `resolve_attribute`, `attribute_values` and
`attribute_totals` are the typed door onto them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
import pypsa

from recordstats.axis import horizon_weight
from recordstats.errors import AttributeNotFoundError, ComponentNotFoundError
from recordstats.time import Window, step_expr, window_conditions
from recordstats.views import _quoted

if TYPE_CHECKING:
    from recordstats.axis import StepAxis
    from recordstats.reader import RecordReader
    from recordstats.time import Step
    from recordstats.views import SourceSpec

# Whitelisted so any other DuckDB type, such as a custom DATE column, reads as
# categorical and is never MIN-scanned.
_NUMERIC_DUCKDB_TYPES = frozenset(
    {
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
        "REAL",
        "DECIMAL",
        "NUMERIC",
    }
)

# Only energy (MWh) sums over time, every other unit means.
_SUM_UNITS = frozenset({"MWh"})

# Port-topology column, which identifies where a member connects and is never a value.
_TOPOLOGY_ATTRIBUTE = "bus"

# Relative to the weight (floored at 1), a smaller leftover is float rounding.
_WEIGHT_TOLERANCE = 1e-9

_OUTPUT_STATUS = "Output"


def _clean(value: Any) -> float | None:
    """`value` as a JSON-safe float, `None` for anything null, NaN or inf."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) or math.isinf(number) else number


def _crumb_threshold(weight: float | pd.Series) -> float | pd.Series:
    """The leftover below which a `weight - covered` remainder is rounding."""
    if isinstance(weight, pd.Series):
        return weight.clip(lower=1.0) * _WEIGHT_TOLERANCE
    return max(1.0, weight) * _WEIGHT_TOLERANCE


@dataclass(frozen=True)
class ResolvedAttribute:
    """Where one attribute's data lives, for the value reads.

    `location` is `"static"` (the component's static frame), `"input"` (only the long
    `input_<name>` view) or `"output"`. `aggregation` is how a numeric attribute
    collapses over members or a window, `None` for a categorical one.
    """

    location: Literal["static", "input", "output"]
    dtype: Literal["numeric", "categorical"]
    unit: str | None
    default: float | str | bool | None
    time_varying: bool
    connection: bool
    aggregation: Literal["sum", "mean"] | None
    description: str | None = None


Buckets = tuple[Window, "StepAxis", dict[object, str]]


@dataclass(frozen=True)
class AttributeValues:
    """An attribute's values over the members of a component.

    `values[k][j]` is step `k` of member `j`, one row and `steps=None` when not varying.
    """

    resolved: ResolvedAttribute
    members: list[str]
    steps: StepAxis | None
    values: list[list[float | str | None]]


def _aggregation(unit: str | None) -> Literal["sum", "mean"]:
    return "sum" if unit in _SUM_UNITS else "mean"


def duckdb_kind(dtype: str) -> Literal["numeric", "categorical"]:
    base = dtype.split("(", maxsplit=1)[0].upper()
    return "numeric" if base in _NUMERIC_DUCKDB_TYPES else "categorical"


def _registry_kind(dtype: Any) -> Literal["numeric", "categorical"]:
    if pd.api.types.is_bool_dtype(dtype):
        return "categorical"
    if pd.api.types.is_numeric_dtype(dtype):
        return "numeric"
    return "categorical"


def numeric_registry_outputs(component: str) -> dict[str, SourceSpec]:
    """`component`'s numeric Output attributes from the pypsa registry."""
    defaults = pypsa.components.types.get(component).defaults
    outputs = defaults[defaults["status"] == _OUTPUT_STATUS]
    result: dict[str, SourceSpec] = {}
    for name, row in outputs.iterrows():
        if _registry_kind(row["dtype"]) != "numeric":
            continue
        unit = row["unit"]
        result[str(name)] = {
            "dtype": "DOUBLE",
            "default": row["default"],
            "unit": unit if isinstance(unit, str) and unit else None,
            "description": None,
            "time_varying": bool(row["varying"]),
            "connection": False,
        }
    return result


def output_specs(reader: RecordReader, component: str) -> dict[str, SourceSpec]:
    """The numeric registry Output attributes of `component` the record holds."""
    if component not in reader.components:
        msg = f"Component '{component}' not found"
        raise ComponentNotFoundError(msg)
    return {
        name: spec
        for name, spec in numeric_registry_outputs(component).items()
        if name in reader.outputs
    }


def resolve(reader: RecordReader, component: str, attribute: str) -> ResolvedAttribute:
    """Where `attribute` lives for `component`.

    Raises `ComponentNotFoundError` for a component the record does not hold,
    `AttributeNotFoundError` for a component it holds but names no such
    attribute.
    """
    if component not in reader.components:
        msg = f"Component '{component}' not found"
        raise ComponentNotFoundError(msg)

    if attribute != _TOPOLOGY_ATTRIBUTE:
        spec = reader.attribute_specs(component).get(attribute)
        if spec is not None:
            kind = duckdb_kind(spec["dtype"])
            # Varying specs are all `DOUBLE`, so a non-numeric one never reaches here.
            if not (spec["time_varying"] and kind != "numeric"):
                default = (
                    _clean(spec["default"]) if kind == "numeric" else spec["default"]
                )
                return ResolvedAttribute(
                    location="input" if spec["time_varying"] else "static",
                    dtype=kind,
                    unit=spec["unit"],
                    default=default,
                    time_varying=spec["time_varying"],
                    connection=spec["connection"],
                    aggregation=_aggregation(spec["unit"])
                    if kind == "numeric"
                    else None,
                    description=spec["description"],
                )

        static_columns = reader.static_columns(component)
        if attribute in static_columns:
            kind = duckdb_kind(static_columns[attribute])
            return ResolvedAttribute(
                location="static",
                dtype=kind,
                unit=None,
                default=None,
                time_varying=False,
                connection=False,
                aggregation="mean" if kind == "numeric" else None,
            )

        output = output_specs(reader, component).get(attribute)
        if output is not None:
            return ResolvedAttribute(
                location="output",
                dtype="numeric",
                unit=output["unit"],
                default=_clean(output["default"]),
                time_varying=output["time_varying"],
                connection=False,
                aggregation=_aggregation(output["unit"]),
            )

    msg = f"'{attribute}' is not an attribute of '{component}'"
    raise AttributeNotFoundError(msg)


def members(reader: RecordReader, component: str) -> list[str]:
    """Every member of `component`'s static frame, sorted, no active filter."""
    view = reader.static_view(component)
    frame = reader.query(f"SELECT name FROM {view} ORDER BY name")  # noqa: S608
    return [str(name) for name in frame["name"]]


def canonical_port_bus(reader: RecordReader, component: str) -> dict[str, str]:
    """`name -> bus` of each member's canonical port, for a connection-scoped read.

    The attached bus for a one-port type, the lowest-`order_key` `role="output"`
    connection for a branch type.
    """
    conns = reader.query(
        f"SELECT name, bus, role, order_key FROM {reader.connections_view(component)}"  # noqa: S608
    )
    attached = conns[conns["role"] == "attached"]
    if not attached.empty:
        return dict(zip(attached["name"], attached["bus"], strict=True))
    outputs = conns[conns["role"] == "output"].sort_values("order_key")
    first = outputs.drop_duplicates(subset="name", keep="first")
    return dict(zip(first["name"], first["bus"], strict=True))


def member_rows(
    reader: RecordReader,
    component: str,
    resolved: ResolvedAttribute,
    member_names: list[str],
) -> list[dict[str, object]]:
    """The member row set backing every long-view CTE, scanned once per read.

    Keyed by each member's canonical port bus when `resolved.connection` is
    set, by `member_names` alone otherwise.
    """
    if resolved.connection:
        canonical = canonical_port_bus(reader, component)
        return [{"name": name, "bus": bus} for name, bus in canonical.items()]
    return [{"name": name} for name in member_names]


def _member_rows_cte(
    rows: list[dict[str, object]], *, connection: bool
) -> tuple[str, dict[str, object]]:
    """A `members` CTE and its bind params, from an already-computed row set."""
    select = "r.name AS name, r.bus AS bus" if connection else "r.name AS name"
    cte = f"WITH members AS (SELECT {select} FROM (SELECT UNNEST($rows) AS r))"  # noqa: S608
    return cte, {"rows": rows}


def broadcast_values(
    reader: RecordReader,
    view: str,
    rows: list[dict[str, object]],
    resolved: ResolvedAttribute,
) -> pd.Series:
    """`name -> value` of every snapshot-less broadcast row of `view`, summed.

    Restricted to `rows`' own members (and their canonical port bus, when
    connection-scoped).
    """
    cte, params = _member_rows_cte(rows, connection=resolved.connection)
    bus_join = " AND o.bus = m.bus" if resolved.connection else ""
    query = (
        f"{cte} SELECT o.name AS name, SUM(o.value) AS value "  # noqa: S608
        f"FROM {view} o JOIN members m ON o.name = m.name{bus_join} "
        "WHERE o.snapshot IS NULL GROUP BY o.name"
    )
    frame = reader.query(query, params)
    return pd.Series(frame["value"].to_numpy(), index=frame["name"])


def covered_grouped(
    reader: RecordReader,
    view: str,
    rows: list[dict[str, object]],
    resolved: ResolvedAttribute,
    window: Window,
) -> pd.DataFrame:
    """`(step_start, name, weighted_sum, weight)` of `view`'s per-snapshot rows.

    `weighted_sum` is `SUM(value * w)` and `weight` is `SUM(w)`, `w` being the
    snapshot's `generators` weighting. Window-filtered and bucketed like the
    statistics engine, restricted to `rows`' own members (and their canonical port
    bus, when connection-scoped). A NULL `value` (pypsa's encoding for an unassigned
    dual) is excluded from the covered set, so its weight does not zero out the
    fallback term.
    """
    cte, params = _member_rows_cte(rows, connection=resolved.connection)
    bus_join = " AND o.bus = m.bus" if resolved.connection else ""
    bucket = step_expr("o.snapshot", window)
    where, window_params = window_conditions("o.snapshot", window)
    params.update(window_params)
    null_guard = "o.snapshot IS NOT NULL AND o.value IS NOT NULL"
    condition = f"{where} AND {null_guard}" if where else f"WHERE {null_guard}"
    query = (
        f"{cte} SELECT {bucket} AS step_start, o.name AS name, "  # noqa: S608
        "SUM(o.value * w.generators) AS weighted_sum, SUM(w.generators) AS weight "
        f"FROM {view} o JOIN members m ON o.name = m.name{bus_join} "
        f"JOIN {reader.snapshot_weightings} w ON o.snapshot = w.snapshot "
        f"{condition} GROUP BY step_start, o.name"
    )
    return reader.query(query, params)


def static_values(
    reader: RecordReader,
    component: str,
    attribute: str,
    resolved: ResolvedAttribute,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> list[float | str | None]:
    """Every member's value of a non-varying `attribute`, aligned with `member_names`.

    A static column reads straight from the wide frame. A non-varying output reads its
    `snapshot IS NULL` broadcast row, falling back to the registry default.
    """
    if resolved.location == "static":
        view = reader.static_view(component)
        frame = reader.query(
            f"SELECT name, {_quoted(attribute)} AS value FROM {view} ORDER BY name"  # noqa: S608
        )
        by_name = dict(zip(frame["name"], frame["value"], strict=True))
    else:
        view = reader.output_view(attribute)
        by_name = broadcast_values(reader, view, rows, resolved).to_dict()

    raw = [by_name.get(member, resolved.default) for member in member_names]
    if resolved.dtype == "numeric":
        return [_clean(v) for v in raw]
    return [None if pd.isna(v) else str(v) for v in raw]


def _long_view(
    reader: RecordReader, attribute: str, resolved: ResolvedAttribute
) -> str:
    return (
        reader.output_view(attribute)
        if resolved.location == "output"
        else reader.attribute_view(attribute)
    )


def step_values(
    reader: RecordReader,
    attribute: str,
    resolved: ResolvedAttribute,
    member_names: list[str],
    rows: list[dict[str, object]],
    buckets: Buckets,
) -> list[list[float | str | None]]:
    """Per-step, per-member values of a time-varying `attribute`.

    `coalesce(per-snapshot row, broadcast row, default)` over each step's snapshots,
    without materialising the member x snapshot grid. A step reads
    `covered_sum + (step_weight - covered_weight) * fallback`, divided by
    `step_weight` when the attribute means rather than sums. A NaN default
    propagates into an uncovered step.
    """
    window, steps, step_start_to_label = buckets
    labels = steps.start
    if not labels:
        return []
    if not member_names:
        return [[] for _ in labels]

    view = _long_view(reader, attribute, resolved)
    broadcast = broadcast_values(reader, view, rows, resolved)
    fallback = broadcast.reindex(member_names)
    fallback = fallback.where(fallback.notna(), resolved.default)

    grouped = covered_grouped(reader, view, rows, resolved, window)
    labelled = grouped.assign(
        step_label=grouped["step_start"].map(step_start_to_label)
    ).dropna(subset=["step_label"])
    if labelled.empty:
        sums = pd.DataFrame(0.0, index=member_names, columns=labels)
        covered = pd.DataFrame(0.0, index=member_names, columns=labels)
    else:
        sums = (
            labelled.pivot_table(
                index="name", columns="step_label", values="weighted_sum", aggfunc="sum"
            )
            .reindex(index=member_names, columns=labels, fill_value=0.0)
            .fillna(0.0)
        )
        covered = (
            labelled.pivot_table(
                index="name", columns="step_label", values="weight", aggfunc="sum"
            )
            .reindex(index=member_names, columns=labels, fill_value=0.0)
            .fillna(0.0)
        )

    weight = pd.Series(steps.weight, index=labels)
    uncovered = covered.rsub(weight)
    # Weights are floats, so a fully-covered cell can leave a rounding crumb.
    uncovered = uncovered.where(
        uncovered.abs().gt(_crumb_threshold(weight), axis=1), 0.0
    )
    # A fully-covered cell contributes exactly 0, though `0 * nan` is `nan`.
    extra = uncovered.mul(fallback, axis=0).where(uncovered != 0, 0.0)
    total = sums.add(extra)
    if _aggregation(resolved.unit) == "mean":
        total = total.div(weight)

    return [[_clean(v) for v in row] for row in total.to_numpy().T]


def horizon_totals(
    reader: RecordReader,
    attribute: str,
    resolved: ResolvedAttribute,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> list[float | None]:
    """One value per member over the whole horizon of a time-varying `attribute`.

    A NaN fallback contributes nothing instead of poisoning the aggregate,
    and a member with no coverage and a NaN fallback has no value. A mean
    divides by the covered weight alone where the fallback is NaN.
    """
    is_datetime = reader.snapshot_is_timestamp
    step: Step = "W" if is_datetime else "snapshot"
    window = Window(is_datetime=is_datetime, step=step, start=None, end=None)
    view = _long_view(reader, attribute, resolved)

    grouped = covered_grouped(reader, view, rows, resolved, window)
    if grouped.empty:
        covered_sum = pd.Series(0.0, index=member_names)
        covered_weight = pd.Series(0.0, index=member_names)
    else:
        totals = grouped.groupby("name")[["weighted_sum", "weight"]].sum()
        totals = totals.reindex(member_names, fill_value=0.0)
        covered_sum = totals["weighted_sum"]
        covered_weight = totals["weight"]

    broadcast = broadcast_values(reader, view, rows, resolved)
    fallback = broadcast.reindex(member_names)
    fallback = fallback.where(fallback.notna(), resolved.default)

    total_weight = horizon_weight(reader)
    uncovered_weight = pd.Series(total_weight, index=member_names).sub(covered_weight)
    # Weights are floats, so a fully-covered member can leave a rounding crumb.
    uncovered_weight = uncovered_weight.where(
        uncovered_weight.abs() > _crumb_threshold(total_weight), 0.0
    )
    # `uncovered * NaN` would poison a covered member, so a NaN fallback adds nothing.
    extra = uncovered_weight.mul(fallback).where(fallback.notna(), 0.0)
    # No coverage and a NaN fallback means no value, not a real zero.
    total = covered_sum.add(extra).where(fallback.notna() | (covered_weight > 0))

    if _aggregation(resolved.unit) == "mean":
        denominator = pd.Series(total_weight, index=member_names).where(
            fallback.notna(), covered_weight
        )
        total = total.div(denominator)
    return [_clean(v) for v in total]
