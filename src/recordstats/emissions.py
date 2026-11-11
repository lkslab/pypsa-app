"""The `emissions` metric: tonnes of CO2 emitted (positive) or removed (negative).

With an atmosphere bus carrier it is that bus's balance, else the generators'
`p / efficiency` times `Carrier.co2_emissions`, else empty. App extension, so
no pypsa parity case.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal
from weakref import WeakKeyDictionary

from recordstats import operation
from recordstats.assets import in_scenario, prepare, same_key, static_scenario
from recordstats.composition import atmosphere_carrier

if TYPE_CHECKING:
    import pandas as pd

    from recordstats.assets import Computation
    from recordstats.reader import RecordReader

__all__ = ["emissions", "emissions_notes", "emissions_unit"]

# Held by the atmosphere's own store, which the balance would count twice.
_STORED = frozenset({"Store", "StorageUnit"})

Path = Literal["atmosphere", "factors", "none"]


_PATHS: WeakKeyDictionary[RecordReader, tuple[Path, str | None]] = WeakKeyDictionary()


def _path(reader: RecordReader) -> tuple[Path, str | None]:
    """The path this record's emissions take, and the atmosphere carrier if any."""
    if reader not in _PATHS:
        _PATHS[reader] = _resolve_path(reader)
    return _PATHS[reader]


def _resolve_path(reader: RecordReader) -> tuple[Path, str | None]:
    carrier = atmosphere_carrier(reader.bus_carrier_summaries())
    if carrier is not None:
        return "atmosphere", carrier
    if reader.emission_factors():
        return "factors", None
    return "none", None


def emissions_unit(_ctx: Computation) -> str:
    """The unit of every path."""
    return "t_co2"


def emissions_notes(ctx: Computation) -> tuple[str, ...]:
    """The note naming the path `ctx`'s record took."""
    path, carrier = _path(ctx.reader)
    if path == "atmosphere":
        return (f"emissions: CO₂ balance of bus carrier '{carrier}'",)
    if path == "factors":
        return ("emissions: carrier emission factors \u00d7 generator primary energy",)
    return ("emissions: no CO₂ bus and no emission factors",)


def emissions(ctx: Computation) -> pd.DataFrame:
    """The emissions of one record, by whichever path it has."""
    path, carrier = _path(ctx.reader)
    if path == "atmosphere":
        return _atmosphere_balance(ctx, str(carrier))
    if path == "factors":
        return _factor_emissions(ctx)
    return operation.grouped(ctx, [], "sum")


def _atmosphere_balance(ctx: Computation, carrier: str) -> pd.DataFrame:
    """The bus carrier's balance without the stores, in a context of its own."""
    filters = ctx.query.filters.model_copy(update={"bus_carrier": carrier})
    query = ctx.query.model_copy(update={"filters": filters})
    components = [c for c in ctx.components if c not in _STORED]
    own = prepare(ctx.reader, query, components, ctx.groupby)
    return operation.grouped(own, operation.balance_pieces(own, "both"), "sum")


def _factor_emissions(ctx: Computation) -> pd.DataFrame:
    """`p / efficiency * co2_emissions` per generator snapshot, weighted and grouped."""
    reader = ctx.reader
    if "Generator" not in ctx.components:
        return operation.grouped(ctx, [], "sum")
    stochastic = reader.meta.stochastic
    carriers = reader.static_view("Carrier")
    factor_scenario = static_scenario(reader, carriers, "k")
    joins = f' JOIN "{carriers}" k ON k.name = p.carrier{factor_scenario}'
    efficiency = "1.0"
    spec = reader.attribute_specs("Generator").get("efficiency")
    if spec is not None:
        # A per-snapshot value takes precedence over the static row, as in pypsa.
        view = reader.attribute_view("efficiency")
        period = same_key("et.period", "o.period", varies=reader.meta.multi_period)
        joins += (
            f' LEFT JOIN "{view}" e ON e.name = p.name AND e.bus = p.bus '
            "AND e.snapshot IS NULL "
            f"AND {in_scenario('e.scenario', 'p.scenario', stochastic=stochastic)}"
            f' LEFT JOIN "{view}" et ON et.name = p.name AND et.bus = p.bus '
            f"AND et.snapshot = o.snapshot AND {period} "
            f"AND {in_scenario('et.scenario', 'p.scenario', stochastic=stochastic)}"
        )
        default = float(spec["default"])
        efficiency = f"NULLIF(COALESCE(et.value, e.value, {default!r}), 0.0)"
    piece = operation.dispatch(
        ctx,
        "Generator",
        "p",
        f"o.value / {efficiency} * CAST(k.co2_emissions AS DOUBLE)",
        0,
        joins,
    )
    return operation.grouped(ctx, [piece], "sum")
