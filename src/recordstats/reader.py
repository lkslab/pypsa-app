"""One reader of a stored record: a DuckDB cursor over a shared `RecordViews`.

A reader is cheap and private to one caller. Its cursor carries the TEMP objects the
engine builds per query, which DuckDB scopes per cursor, so two readers of one cached
record never see each other's scratch tables. The views themselves live on the shared
connection and are built once per record.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Self, cast

import narwhals as nw
import pandas as pd

from recordstats import attributes, axis, buses, composition
from recordstats.attributes import AttributeValues
from recordstats.errors import (
    ComponentNotFoundError,
    FlatRecordRequired,
    RecordReadError,
)
from recordstats.views import BOOKKEEPING_COLUMNS, NAME_COLUMN, _quoted

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime
    from types import TracebackType

    from duckdb import DuckDBPyRelation

    from recordstats.attributes import ResolvedAttribute
    from recordstats.axis import Horizon, StepAxis
    from recordstats.composition import BusCarrierSummary, SnapshotSummary
    from recordstats.query import StatisticsFrame, StatisticsQuery
    from recordstats.time import Step
    from recordstats.views import RecordMeta, RecordViews, SourceSpec

# An output holding any of these frames means the record was solved.
_RESULT_OUTPUTS = frozenset({"p_nom_opt", "s_nom_opt", "e_nom_opt", "p", "p0"})

_CONNECTION_COLUMNS = ["name", "bus", "role", "order_key"]


class RecordReader:
    """A cursor on one record, handed out by `recordstats.cache.open_record`.

    `release` tells the cache the reader is done; it runs once, on `close`.
    """

    def __init__(self, views: RecordViews, release: Callable[[], None]) -> None:
        self.views = views
        self._release = release
        self._closed = False
        self._cursor = views.con.cursor()

    def query(self, sql: str, params: dict[str, object] | None = None) -> pd.DataFrame:
        """Run `sql` on this reader's cursor, the record's views included."""
        try:
            return cast(
                "pd.DataFrame", self._cursor.execute(sql, params or {}).fetchdf()
            )
        except Exception as exc:
            msg = "the record could not be queried"
            raise RecordReadError(msg) from exc

    def close(self) -> None:
        """Close the cursor and release the record, once."""
        if self._closed:
            return
        self._closed = True
        try:
            self._cursor.close()
        finally:
            self._release()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def components(self) -> frozenset[str]:
        return self.views.components

    @property
    def connected(self) -> frozenset[str]:
        return self.views.connected

    @property
    def outputs(self) -> frozenset[str]:
        return self.views.outputs

    @property
    def snapshot_is_timestamp(self) -> bool:
        return self.views.snapshot_is_timestamp

    @property
    def snapshot_count(self) -> int:
        return self.views.snapshot_count

    @property
    def meta(self) -> RecordMeta:
        return self.views.meta

    @property
    def snapshot_axis(self) -> str:
        return self.views.snapshot_axis

    @property
    def snapshot_weightings(self) -> str:
        return self.views.snapshot_weightings

    @property
    def period_weightings(self) -> str:
        return self.views.period_weightings

    @property
    def scenario_weightings(self) -> str:
        return self.views.scenario_weightings

    @property
    def network_meta(self) -> str:
        return self.views.network_meta

    @property
    def network_metadata(self) -> str:
        return self.views.network_metadata

    def static_view(self, component: str) -> str:
        return self.views.static_view(component)

    def connections_view(self, component: str) -> str:
        return self.views.connections_view(component)

    def output_view(self, attribute: str) -> str:
        return self.views.output_view(attribute)

    def attribute_view(self, attribute: str) -> str:
        return self.views.attribute_view(attribute)

    def attribute_specs(self, component: str) -> dict[str, SourceSpec]:
        return self.views.attribute_specs(component)

    def component_description(self, component: str) -> str | None:
        return self.views.component_description(component)

    def static_columns(self, component: str) -> dict[str, str]:
        return self.views.static_columns(component)

    def view_columns(self, view: str) -> list[str]:
        return self.views.view_columns(view)

    def statistics(self, query: StatisticsQuery) -> StatisticsFrame:
        """`query` over this record: one single-network frame, no `network` column."""
        # Deferred so a reader that never runs statistics does not load the engine.
        from recordstats.engine import compute_on_reader  # noqa: PLC0415

        return compute_on_reader(query, self)

    def statistics_unit(self, query: StatisticsQuery) -> str | None:
        """The unit `statistics(query)` reports, without building its frame."""
        from recordstats.engine import metric_unit  # noqa: PLC0415

        return metric_unit(query, self)

    @property
    def flat(self) -> bool:
        """Whether the record is single-period and deterministic."""
        return not self.meta.multi_period and not self.meta.stochastic

    @property
    def has_results(self) -> bool:
        """Whether the record holds the outputs of a solve."""
        return bool(self.outputs & _RESULT_OUTPUTS)

    def require_flat(self) -> None:
        """Raise `FlatRecordRequired` unless the record is `flat`."""
        if not self.flat:
            raise FlatRecordRequired

    def static(
        self, component: str, columns: Sequence[str] | None = None
    ) -> pd.DataFrame:
        """`component`'s static frame, `name` first, then `columns` or all of them.

        Raises `ComponentNotFoundError` for a type the record does not hold,
        `RecordReadError` for a column the frame lacks.
        """
        view = self.views.static_view(component)
        available = self.views.static_columns(component)
        wanted = list(available) if columns is None else list(columns)
        unknown = [n for n in wanted if n != NAME_COLUMN and n not in available]
        if unknown:
            msg = f"'{component}' has no column {unknown[0]!r}"
            raise RecordReadError(msg)
        select = ", ".join(
            _quoted(name)
            for name in [NAME_COLUMN, *(c for c in wanted if c != NAME_COLUMN)]
        )
        return self.query(f"SELECT {select} FROM {view}")  # noqa: S608

    def bus_locations(self) -> pd.DataFrame:
        """One row per bus with its location and coordinates, `NaN` when unplaced."""
        return buses.bus_locations(self)

    def connections(self, component: str) -> pd.DataFrame:
        """`name, bus, role, order_key` of `component`'s connection rows.

        Empty when the record holds the type but nothing connects it; raises
        `ComponentNotFoundError` when it holds no such type.
        """
        if component not in self.components:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        if component not in self.connected:
            return pd.DataFrame(columns=_CONNECTION_COLUMNS)
        view = self.views.connections_view(component)
        return self.query(f"SELECT {', '.join(_CONNECTION_COLUMNS)} FROM {view}")  # noqa: S608

    def members(self, component: str) -> list[str]:
        """Every member name of `component`, sorted, inactive ones included."""
        return attributes.members(self, component)

    def carriers(self) -> list[str]:
        """The distinct non-null carriers of the buses, sorted."""
        if "Bus" not in self.components or "carrier" not in self.static_columns("Bus"):
            return []
        frame = self.query(
            f"SELECT DISTINCT carrier FROM {self.static_view('Bus')} "  # noqa: S608
            "WHERE carrier IS NOT NULL ORDER BY carrier"
        )
        return [str(carrier) for carrier in frame["carrier"]]

    def bus_carrier_summaries(self) -> tuple[BusCarrierSummary, ...]:
        """One summary per bus carrier: unit, buses, asset carriers and load."""
        return composition.bus_carrier_summaries(self)

    def asset_carriers(
        self, component: str, *, energy_only: bool = False
    ) -> tuple[str, ...]:
        """The sorted carriers of `component`; `energy_only` drops mass-bus assets."""
        return composition.asset_carriers(self, component, energy_only=energy_only)

    def snapshot_summary(self) -> SnapshotSummary:
        """The snapshot count, span, inferred step and weighted hours."""
        return composition.snapshot_summary(self)

    def component_counts(self) -> dict[str, int]:
        """The member count of each component the record holds."""
        return composition.component_counts(self)

    def countries(self) -> tuple[str, ...]:
        """The sorted bus countries, empty when Bus has no `country` column."""
        return composition.countries(self)

    def emission_factors(self) -> dict[str, float]:
        """The non-zero `Carrier.co2_emissions` values by carrier."""
        return composition.emission_factors(self)

    def co2_limit(self) -> float | None:
        """The tightest global CO2 cap below 1e12, None without one."""
        return composition.co2_limit(self)

    def metadata(self) -> dict[str, Any]:
        """The network's `meta`, each top-level value decoded from JSON."""
        frame = self.query(
            f"SELECT key, CAST(value AS VARCHAR) AS value FROM {self.network_metadata}"  # noqa: S608
        )
        return {
            str(key): json.loads(value)
            for key, value in zip(frame["key"], frame["value"], strict=True)
        }

    def snapshots(self) -> pd.Index:
        """The distinct snapshots ascending, a `DatetimeIndex` on a timestamp axis."""
        values = axis.axis(self)["snapshot"]
        if self.snapshot_is_timestamp:
            return pd.DatetimeIndex(values)
        return pd.Index(values)

    def horizon(self) -> Horizon | None:
        """The whole axis' start, end and count, `None` when it is empty."""
        return axis.horizon(axis.axis(self), is_datetime=self.snapshot_is_timestamp)

    def effective_step(self, step: Step | None) -> Step:
        """`step` or `"all"`; a non-timestamp axis coerces any other to `"snapshot"`."""
        return axis.effective_step(step, is_datetime=self.snapshot_is_timestamp)

    def steps(
        self,
        step: Step | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> StepAxis:
        """The buckets `step` cuts the (windowed) axis into, effective step applied."""
        return axis.bucket(self, step, start, end)[1]

    def weightings(self) -> pd.DataFrame:
        """`period, snapshot, objective, generators, stores`, one row per snapshot."""
        return self.query(
            "SELECT period, snapshot, objective, generators, stores "  # noqa: S608
            f"FROM {self.snapshot_weightings} ORDER BY period, snapshot"
        )

    def output_specs(self, component: str) -> dict[str, SourceSpec]:
        """The numeric registry Output attributes of `component` the record holds."""
        return attributes.output_specs(self, component)

    def resolve_attribute(self, component: str, attribute: str) -> ResolvedAttribute:
        """Where `attribute` of `component` lives and how it reads.

        Raises `ComponentNotFoundError` and `AttributeNotFoundError`.
        """
        return attributes.resolve(self, component, attribute)

    def attribute_values(
        self,
        component: str,
        attribute: str,
        *,
        step: Step | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> AttributeValues:
        """`attribute` of every member of `component`, per step when it varies.

        Needs a flat record. A non-varying attribute reads one row and no
        steps; a varying one reads one row per bucket of `step` over the
        window.
        """
        self.require_flat()
        resolved = attributes.resolve(self, component, attribute)
        names = attributes.members(self, component)
        rows = attributes.member_rows(self, component, resolved, names)
        if not resolved.time_varying:
            raw = attributes.static_values(
                self, component, attribute, resolved, names, rows
            )
            return AttributeValues(resolved, names, None, [raw])
        buckets = axis.bucket(self, step, start, end)
        values = attributes.step_values(self, attribute, resolved, names, rows, buckets)
        return AttributeValues(resolved, names, buckets[1], values)

    def attribute_totals(self, component: str, attribute: str) -> list[float | None]:
        """One value per member over the whole horizon, sorted by member name.

        A non-varying attribute reads its static value. Needs a flat record.
        """
        self.require_flat()
        resolved = attributes.resolve(self, component, attribute)
        if resolved.dtype != "numeric":
            msg = f"attribute '{attribute}' is categorical and has no total"
            raise RecordReadError(msg)
        names = attributes.members(self, component)
        rows = attributes.member_rows(self, component, resolved, names)
        if resolved.time_varying:
            return attributes.horizon_totals(self, attribute, resolved, names, rows)
        return cast(
            "list[float | None]",
            attributes.static_values(self, component, attribute, resolved, names, rows),
        )

    def attribute_range(
        self, component: str, attribute: str
    ) -> tuple[float | None, float | None]:
        """MIN and MAX of `attribute` over `component`'s own members.

        Read from the static column, or from the long view of a varying attribute or an
        output, `(None, None)` when nothing holds a value.
        """
        resolved = attributes.resolve(self, component, attribute)
        if resolved.dtype != "numeric":
            return None, None
        if resolved.location == "static":
            column = _quoted(attribute)
            frame = self.query(
                f"SELECT MIN({column}) AS lo, MAX({column}) AS hi "  # noqa: S608
                f"FROM {self.static_view(component)}"
            )
        else:
            view = (
                self.output_view(attribute)
                if resolved.location == "output"
                else self.attribute_view(attribute)
            )
            frame = self.query(
                f"SELECT MIN(value) AS lo, MAX(value) AS hi FROM {view} "  # noqa: S608
                f"WHERE name IN (SELECT name FROM {self.static_view(component)})"
            )
        low, high = frame.iloc[0]["lo"], frame.iloc[0]["hi"]
        return (
            None if pd.isna(low) else float(low),
            None if pd.isna(high) else float(high),
        )

    def port_attribute(self, component: str, attribute: str) -> pd.DataFrame:
        """`name, bus, value` of the snapshot-less rows of a connection attribute.

        Only `component`'s own members, and needs a flat record.
        """
        self.require_flat()
        members = self.static_view(component)
        return self.query(
            f"SELECT name, bus, value FROM {self.attribute_view(attribute)} "  # noqa: S608
            f"WHERE snapshot IS NULL AND name IN (SELECT name FROM {members})"
        )

    def varying_members(self, component: str, attribute: str) -> frozenset[str]:
        """The `component` names with a per-snapshot row for `attribute`.

        The long attribute view has no component column, so a name shared across
        components also matches when another component varies it.
        """
        members = self.static_view(component)
        found = self.query(
            f"SELECT DISTINCT name FROM {self.attribute_view(attribute)} "  # noqa: S608
            f"WHERE snapshot IS NOT NULL AND name IN (SELECT name FROM {members})"
        )
        return frozenset(found["name"].astype(str))

    def relation(self, component: str) -> nw.LazyFrame[Any]:
        """`component`'s static frame as a lazy frame over the cursor, `name` first.

        Bookkeeping columns are left out. Slicing it runs in DuckDB.
        """
        # duckdb 2's stubs match narwhals' eager protocol; a relation is lazy.
        frame = cast(
            "nw.LazyFrame[Any]",
            nw.from_native(self._cursor.table(self.views.static_view(component))),
        )
        columns = [
            name
            for name in frame.collect_schema().names()
            if name != NAME_COLUMN and name not in BOOKKEEPING_COLUMNS
        ]
        return frame.select(NAME_COLUMN, *columns)

    def transmission_branches(self, bus_carrier: str | None) -> pd.DataFrame:
        """Branches with at least two ports on one bus carrier, exact strings.

        Columns `component`, `name`, `carrier`, `bus_carrier`; `None` considers
        every bus carrier.
        """
        # Deferred like `statistics`, so the engine's SQL builders load on first use.
        from recordstats.assets import transmission_branches  # noqa: PLC0415

        return transmission_branches(self, bus_carrier)


def sliced(frame: nw.LazyFrame[Any], *, offset: int, limit: int) -> nw.LazyFrame[Any]:
    """`frame` narrowed to the `offset`/`limit` window, still unexecuted.

    Uses the DuckDB LIMIT, since narwhals `head(offset + limit)` reads the whole table.
    """
    relation = cast("DuckDBPyRelation", frame.to_native())
    return cast(
        "nw.LazyFrame[Any]", nw.from_native(relation.limit(limit, offset=offset))
    )
