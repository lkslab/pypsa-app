"""Component-agnostic machinery for resolving and reading one record "source".

A source names one column of a component type: a static frame column, a
manifest-declared input attribute (static or time-varying), or a numeric
output attribute the record actually holds. `resolve_source` finds where a
name lives (`pypsa.components.types.get`, read for its static metadata only -
never a `pypsa.Network` built from the record) and `source_aggregation` says
how a time-varying numeric source collapses over a window; the value helpers
below then read the actual per-member (and, for a time-varying source,
per-step) data.

No component-type restriction lives here - which types a caller exposes is
its own job. `map/catalog.py` gates on `MAP_COMPONENTS` before ever calling
in, so this module stays reusable for a caller with a different (or no) gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
import pypsa

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.record import ComponentNotFoundError
from pypsa_app.backend.services.statistics import time
from pypsa_app.backend.services.statistics.time import (
    MapFrameSteps,
    Window,
    bucketed_axis,
    steps_metadata,
)
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from pypsa_app.backend.services.record import RecordSQL

# DuckDB numeric type families. Whitelisted rather than blacklisted (a custom
# static column can carry any DuckDB type the writer chose, e.g. DATE or
# LIST): anything not named here reads as categorical, never MIN-scanned.
# Parameterised forms (`DECIMAL(18,3)`) are matched on their base name.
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

# Aggregating a time-varying source by sum rather than mean: only energy
# (MWh) is extensive over time. Power (MW/MVar/MVA) is intensive - it means,
# matching the `flow` statistic - and everything else (prices, ratios,
# angles) means too.
_SUM_UNITS = frozenset({"MWh"})

# The manifest's own name for a component's port-topology column (`bus0`/
# `bus1`/... folded into one `bus` column by the record's connection schema).
# It identifies where a member connects, never a source of data to size or
# color by.
TOPOLOGY_ATTRIBUTE = "bus"

# Below this, relative to the weight it is left over from (floored at 1), a
# leftover step weight is float rounding, not an uncovered snapshot.
WEIGHT_TOLERANCE = 1e-9


def weight_crumb_threshold(weight: float | pd.Series) -> float | pd.Series:
    """The leftover below which a `weight - covered` remainder is rounding."""
    if isinstance(weight, pd.Series):
        return weight.clip(lower=1.0) * WEIGHT_TOLERANCE
    return max(1.0, weight) * WEIGHT_TOLERANCE


# The registry's own name for whether a row is an input or an output attribute.
_OUTPUT_STATUS = "Output"


class UnknownSourceError(DomainError):
    """No such source column exists for a component type."""

    status_code = 404


@dataclass(frozen=True)
class ResolvedSource:
    """Where one column's data lives, for the values service to read it.

    `location` names which record door to use: `"static"` for a column of the
    component's own static frame, `"input"` for a manifest attribute that only
    lives in the long `input_<name>` view, `"output"` for a numeric output
    attribute. Statistics never resolve here - their values keep coming from
    `metrics`/`frames`.
    """

    location: Literal["static", "input", "output"]
    dtype: Literal["numeric", "categorical"]
    unit: str | None
    default: float | str | bool | None
    time_varying: bool
    connection: bool


def source_aggregation(unit: str | None) -> Literal["sum", "mean"]:
    """How a time-varying numeric source collapses over a window.

    Energy sums; power and everything else (prices, ratios, angles) means.
    """
    return "sum" if unit in _SUM_UNITS else "mean"


def duckdb_kind(dtype: str) -> Literal["numeric", "categorical"]:
    base = dtype.split("(", maxsplit=1)[0].upper()
    return "numeric" if base in _NUMERIC_DUCKDB_TYPES else "categorical"


def quote_identifier(name: str) -> str:
    """`name` as a double-quoted DuckDB identifier, embedded quotes doubled.

    The only safe way to interpolate a name the record door did not itself
    generate (a custom static column can be any string an uploaded network's
    author chose) into a SQL string.
    """
    return '"' + name.replace('"', '""') + '"'


def _registry_kind(dtype: Any) -> Literal["numeric", "categorical"]:
    if pd.api.types.is_bool_dtype(dtype):
        return "categorical"
    if pd.api.types.is_numeric_dtype(dtype):
        return "numeric"
    return "categorical"


@dataclass(frozen=True)
class RegistryAttr:
    unit: str | None
    default: Any
    varying: bool


def numeric_registry_outputs(component: str) -> dict[str, RegistryAttr]:
    """`component`'s numeric Output attributes, straight from the pypsa registry.

    Metadata only (`pypsa.components.types.get`) - no network, no data.
    """
    defaults = pypsa.components.types.get(component).defaults
    outputs = defaults[defaults["status"] == _OUTPUT_STATUS]
    result: dict[str, RegistryAttr] = {}
    for name, row in outputs.iterrows():
        if _registry_kind(row["dtype"]) != "numeric":
            continue
        unit = row["unit"]
        result[str(name)] = RegistryAttr(
            unit=unit if isinstance(unit, str) and unit else None,
            default=row["default"],
            varying=bool(row["varying"]),
        )
    return result


def resolve_source(sql: RecordSQL, component: str, source: str) -> ResolvedSource:
    """Where `source` lives for `component`.

    Raises `ComponentNotFoundError` for a component the record does not hold,
    `UnknownSourceError` for a component it holds but names no such source.
    Never resolves a statistic - those are `metrics`/`frames`' own
    values, not a column the record door can hand back by name. Carries no
    component-type restriction of its own; a caller exposing only some
    component types (the map lens' `MAP_COMPONENTS`) gates before calling in.
    """
    if component not in sql.components:
        msg = f"Component '{component}' not found"
        raise ComponentNotFoundError(msg)

    if source != TOPOLOGY_ATTRIBUTE:
        specs = sql.attribute_specs(component)
        spec = specs.get(source)
        if spec is not None:
            kind = duckdb_kind(spec["dtype"])
            # Defensive: `attribute_specs` reports every varying attribute as
            # `DOUBLE` (its long view always casts `value` to DOUBLE), so a
            # non-numeric time-varying spec never actually reaches here today.
            if not (spec["time_varying"] and kind != "numeric"):
                default = (
                    clean_float(spec["default"])
                    if kind == "numeric"
                    else spec["default"]
                )
                return ResolvedSource(
                    location="input" if spec["time_varying"] else "static",
                    dtype=kind,
                    unit=spec["unit"],
                    default=default,
                    time_varying=spec["time_varying"],
                    connection=spec["connection"],
                )

        static_columns = sql.static_columns(component)
        if source in static_columns:
            return ResolvedSource(
                location="static",
                dtype=duckdb_kind(static_columns[source]),
                unit=None,
                default=None,
                time_varying=False,
                connection=False,
            )

        outputs = numeric_registry_outputs(component)
        attr = outputs.get(source)
        if attr is not None and source in sql.outputs:
            return ResolvedSource(
                location="output",
                dtype="numeric",
                unit=attr.unit,
                default=clean_float(attr.default),
                time_varying=attr.varying,
                connection=False,
            )

    msg = f"'{source}' is not a source of '{component}'"
    raise UnknownSourceError(msg)


def members(sql: RecordSQL, component: str) -> list[str]:
    """Every member of `component`'s static frame, sorted - no active filter.

    The geo payload draws inactive members too, so the values service must
    hand back one value per member regardless of `active`.
    """
    view = sql.static(component)
    frame = sql.query(f"SELECT name FROM {view} ORDER BY name")  # noqa: S608
    return list(frame["name"])


def canonical_port_bus(sql: RecordSQL, component: str) -> dict[str, str]:
    """`name -> bus` of each member's canonical port, for a connection-scoped read.

    The attached bus for a one-port type, the first output port (lowest
    connection `order_key` among `role="output"` rows) for a branch type -
    mirroring pypsa's own port-1 reading of `Link.efficiency`.
    """
    conn_view = sql.connections_of(component)
    conns = sql.query(f"SELECT name, bus, role, order_key FROM {conn_view}")  # noqa: S608
    attached = conns[conns["role"] == "attached"]
    if not attached.empty:
        return dict(zip(attached["name"], attached["bus"], strict=True))
    outputs = conns[conns["role"] == "output"].sort_values("order_key")
    first = outputs.drop_duplicates(subset="name", keep="first")
    return dict(zip(first["name"], first["bus"], strict=True))


def member_rows(
    sql: RecordSQL, component: str, resolved: ResolvedSource, member_names: list[str]
) -> list[dict[str, object]]:
    """The member row set backing every long-view CTE, scanned once per request.

    Keyed by each member's canonical port bus when `resolved.connection` is
    set (one `connections_of` scan), by `member_names` alone otherwise -
    `member_names` is `network_source_values`'s own already-fetched
    static-frame read, never a second scan of it.
    """
    if resolved.connection:
        canonical = canonical_port_bus(sql, component)
        return [{"name": name, "bus": bus} for name, bus in canonical.items()]
    return [{"name": name} for name in member_names]


def _member_rows_cte(
    rows: list[dict[str, object]], *, connection: bool
) -> tuple[str, dict[str, object]]:
    """A `members` CTE and its bind params, from an already-computed row set.

    Passed as a bound `LIST<STRUCT>` and unnested, rather than pulling the
    whole long view into pandas first.
    """
    select = "r.name AS name, r.bus AS bus" if connection else "r.name AS name"
    cte = f"WITH members AS (SELECT {select} FROM (SELECT UNNEST($rows) AS r))"  # noqa: S608
    return cte, {"rows": rows}


def broadcast_values(
    sql: RecordSQL, view: str, rows: list[dict[str, object]], resolved: ResolvedSource
) -> pd.Series:
    """`name -> value` of every `snapshot IS NULL` ("broadcast") row of `view`.

    A broadcast row is a scalar override applying to every snapshot rather
    than a genuine per-snapshot series. Restricted to `rows`' own members
    (and their canonical port bus, when connection-scoped), and duplicate
    rows for one member are summed, mirroring `metrics._opt_column`.
    """
    cte, params = _member_rows_cte(rows, connection=resolved.connection)
    bus_join = " AND o.bus = m.bus" if resolved.connection else ""
    query = (
        f"{cte} SELECT o.name AS name, SUM(o.value) AS value "  # noqa: S608
        f"FROM {view} o JOIN members m ON o.name = m.name{bus_join} "
        "WHERE o.snapshot IS NULL GROUP BY o.name"
    )
    frame = sql.query(query, params)
    return pd.Series(frame["value"].to_numpy(), index=frame["name"])


def covered_grouped(
    sql: RecordSQL,
    view: str,
    rows: list[dict[str, object]],
    resolved: ResolvedSource,
    window: Window,
) -> pd.DataFrame:
    """`(step_start, name, weighted_sum, weight)` of `view`'s per-snapshot rows.

    `weighted_sum` is `SUM(value * w)` and `weight` is `SUM(w)`, `w` being the
    snapshot's `generators` weighting.

    Window-filtered and bucketed exactly like `frames`' own grouped-sum
    queries: grouped to `(name, step_start)` in DuckDB rather than pulled
    whole into pandas, restricted to `rows`' own members (and their canonical
    port bus, when connection-scoped). A NULL `value` (pypsa's own encoding
    for an unassigned dual, e.g. a whole-column-NaN `mu_upper`) is excluded
    from the covered set entirely, so such a row falls through the coalesce
    to the member's broadcast/default like a genuinely absent one - counting
    its weight would zero out the fallback term for a step that is actually
    uncovered.
    """
    cte, params = _member_rows_cte(rows, connection=resolved.connection)
    bus_join = " AND o.bus = m.bus" if resolved.connection else ""
    step_expr = time.step_expr("o.snapshot", window)
    where, window_params = time.window_conditions("o.snapshot", window)
    params.update(window_params)
    null_guard = "o.snapshot IS NOT NULL AND o.value IS NOT NULL"
    condition = f"{where} AND {null_guard}" if where else f"WHERE {null_guard}"
    query = (
        f"{cte} SELECT {step_expr} AS step_start, o.name AS name, "  # noqa: S608
        "SUM(o.value * w.generators) AS weighted_sum, SUM(w.generators) AS weight "
        f"FROM {view} o JOIN members m ON o.name = m.name{bus_join} "
        f"JOIN {sql.snapshot_weightings} w ON o.snapshot = w.snapshot "
        f"{condition} GROUP BY step_start, o.name"
    )
    return sql.query(query, params)


def static_values(
    sql: RecordSQL,
    component: str,
    source: str,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> list[float | str | None]:
    """Every member's value of a non-varying `source`, aligned with `member_names`.

    A static column reads straight from the wide frame. A manifest attribute
    the frame never materialised (every member holds its default) reads the
    manifest default for every member. A non-varying output reads its
    `snapshot IS NULL` broadcast row, falling back to the registry default.
    """
    if resolved.location == "static":
        static_columns = sql.static_columns(component)
        if source in static_columns:
            view = sql.static(component)
            quoted = quote_identifier(source)
            frame = sql.query(
                f"SELECT name, {quoted} AS value FROM {view} ORDER BY name"  # noqa: S608
            )
            by_name = dict(zip(frame["name"], frame["value"], strict=True))
        else:
            by_name = {}
    else:
        view = sql.output(source)
        by_name = broadcast_values(sql, view, rows, resolved).to_dict()

    raw = [by_name.get(member, resolved.default) for member in member_names]
    if resolved.dtype == "numeric":
        return [clean_float(v) for v in raw]
    return [None if pd.isna(v) else str(v) for v in raw]


def time_varying_values(
    sql: RecordSQL,
    source: str,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
    window: Window,
) -> tuple[MapFrameSteps, list[list[float | str | None]]]:
    """Per-member, per-step values of a time-varying `source`.

    `coalesce(per-snapshot row, broadcast row, default)` over each step's
    snapshots, without ever materialising the member x snapshot grid:
    per-snapshot rows are grouped to `(name, step_start) -> (sum, weight)` in
    DuckDB, each member's fallback (its broadcast value, else the source's
    own default) covers the rest of the step's weight -
    `covered_sum + (step_weight - covered_weight) * fallback`, divided by
    `step_weight` too when the source means rather than sums. Weights are the
    `generators` snapshot weighting.
    """
    view = (
        sql.output(source) if resolved.location == "output" else sql.attribute(source)
    )
    bucketed = bucketed_axis(sql, window)
    steps_meta, step_start_to_label = steps_metadata(bucketed, window)
    steps = steps_meta["start"]
    if not steps:
        return steps_meta, []
    if not member_names:
        return steps_meta, [[] for _ in steps]

    broadcast = broadcast_values(sql, view, rows, resolved)
    fallback = broadcast.reindex(member_names)
    fallback = fallback.where(fallback.notna(), resolved.default)

    grouped = covered_grouped(sql, view, rows, resolved, window)
    if grouped.empty:
        sums = pd.DataFrame(0.0, index=member_names, columns=steps)
        covered = pd.DataFrame(0.0, index=member_names, columns=steps)
    else:
        labelled = grouped.assign(
            step_label=grouped["step_start"].map(step_start_to_label)
        ).dropna(subset=["step_label"])
        if labelled.empty:
            sums = pd.DataFrame(0.0, index=member_names, columns=steps)
            covered = pd.DataFrame(0.0, index=member_names, columns=steps)
        else:
            sums = (
                labelled.pivot_table(
                    index="name",
                    columns="step_label",
                    values="weighted_sum",
                    aggfunc="sum",
                )
                .reindex(index=member_names, columns=steps, fill_value=0.0)
                .fillna(0.0)
            )
            covered = (
                labelled.pivot_table(
                    index="name", columns="step_label", values="weight", aggfunc="sum"
                )
                .reindex(index=member_names, columns=steps, fill_value=0.0)
                .fillna(0.0)
            )

    weight = pd.Series(steps_meta["weight"], index=steps)
    uncovered = covered.rsub(weight)
    # Weights are floats, so a fully-covered cell can leave a rounding crumb.
    uncovered = uncovered.where(
        uncovered.abs().gt(weight_crumb_threshold(weight), axis=1), 0.0
    )
    # A fully-covered cell must contribute exactly 0 regardless of `fallback`
    # (`0 * nan` is `nan`, not 0) - the fallback is irrelevant once every
    # snapshot in the step already has its own row.
    extra = uncovered.mul(fallback, axis=0).where(uncovered != 0, 0.0)
    total = sums.add(extra)
    if source_aggregation(resolved.unit) == "mean":
        total = total.div(weight)

    values: list[list[float | str | None]] = [
        [clean_float(v) for v in row] for row in total.to_numpy().T
    ]
    return steps_meta, values
