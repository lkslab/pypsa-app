"""The `compare` source: one statistic across 2 to 12 scenarios, side by side.

Each network is measured on its own (`measure`), with its own profile: its own
sector classification places its carriers, its own currency letters its
costs, its own atmosphere bus or emission factors give its emissions. The
networks are then set against each other in the order the definition lists
them, the first being the reference unless the query names another:

- `stacked`: a bar per scenario, stacked by `by`, the net total marked;
- `delta`: each scenario's change against the reference, stacked; over two
  scenarios a waterfall from the reference's total to the other's;
- `dots`: a row per group, a dot per scenario, for quantities that do not
  add up (prices, capacity factors, market values);
- `lines`: a line per scenario, a duration curve or a mean per month;
- `scorecard`: headline indicators by scenario, shaded by their change.

Panels (`panels`) split any bar form into small multiples, each with its own
value axis: a sector's flows are in its own unit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

import pandas as pd

from pypsa_app.backend.schemas.charts import (
    ChartSpec,
    CompareQuery,
    Encoding,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.compare import (
    NET_CHANGE,
    NETWORK,
    Groups,
    dots,
    panelled,
    scenario_lines,
    stacked,
    waterfall,
)
from pypsa_app.backend.services.charts.currency import priced
from pypsa_app.backend.services.charts.encoding import FOLDED, TIME_COLUMNS
from pypsa_app.backend.services.charts.profile import RecordProfile, record_profile
from pypsa_app.backend.services.charts.sectors import OTHER, SECTOR_OPTIONS
from pypsa_app.backend.services.charts.sources.compare_measure import (
    CAPITAL,
    COSTS,
    FLOWS,
    INTENSIVE,
    NOISE,
    OPERATIONAL,
    Measured,
    common_energy_unit,
    measure,
    period_of,
    present_bus_carriers,
    short_name,
)
from pypsa_app.backend.services.charts.sources.compare_scorecard import (
    scorecard_spec,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError, chart_data
from recordstats.engine import compute_statistics
from recordstats.query import (
    STATIC_METRICS,
    StatisticsQuery,
)
from recordstats.vocabulary import StatisticsFilters

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.compilers.axes import Drawn

# Panels across, by how many scenarios each panel's axis carries.
_WIDE_PANELS_FROM: Final = 6
_MONTHS: Final = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


class CompareSource:
    """One statistic across several scenarios."""

    name: Final = "compare"
    description = (
        "One statistic across 2 to 12 scenarios (networks), side by side: a "
        "stacked bar per scenario by sector, carrier, bus carrier or capex/opex "
        "with the net total marked; each scenario's change against the "
        "reference (a waterfall over two); dot rows for prices, capacity "
        "factors and market values; a line per scenario; or a scorecard of "
        "headline indicators. Emissions compare as metric=emissions."
    )
    query_model = CompareQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002 panels are the query's
    ) -> ChartSpec:
        """Measure every network, set them against each other and draw `form`."""
        params = cast("CompareQuery", query)  # parse_definition validated it
        if len(network_ids) < 2:  # noqa: PLR2004 a comparison is of two or more
            msg = "a comparison needs at least two networks"
            raise ChartRenderError(msg)
        _check_form(form, params)
        networks = list(network_ids)
        reference = _reference(params.reference, records, networks)
        profiles = [record_profile(r) for r in records]
        if form == "scorecard":
            return scorecard_spec(self.name, profiles, records, networks, reference)
        if form == "lines":
            return _lines(self.name, params, profiles, records, networks)
        measured = [
            measure(params, record, network)
            for record, network in zip(records, networks, strict=True)
        ]
        notes = _network_notes(measured, networks)
        frame, units = _assemble(measured, networks, notes)
        frame = _keep_sectors(frame, params, measured)
        dimension = _group_dimension(params)
        frame = _fold(frame, params, form, notes, _weights(params, profiles))
        drawn, frame, units = _draw(
            form, params, frame, units, networks, reference, dimension, notes
        )
        carriers = set().union(*(m.carriers for m in measured))
        if dimension in ("carrier", "bus_carrier"):
            carriers |= {str(g) for g in frame["group"]}
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=_one_unit(units),
            notes=[*notes, *drawn.notes],
            carriers=carrier_styles(records, carriers),
            ordinal=_ordinal(profiles),
            encoding=Encoding(x=NETWORK) if form in ("stacked", "delta") else None,
            data=chart_data(frame),
        )


def _check_form(form: str, params: CompareQuery) -> None:
    """Refuse a query the form cannot draw, naming what to change."""
    metric = params.metric
    if params.by == "cost_type" and metric != "system_cost":
        msg = "by: cost_type splits system_cost alone into capital and operational"
        raise ChartRenderError(msg)
    if metric in INTENSIVE and form in ("stacked", "delta"):
        msg = (
            f"{metric} does not add up over carriers or scenarios; compare it "
            "with the dots form (relative=change for the change)"
        )
        raise ChartRenderError(msg)
    if metric in INTENSIVE and params.by == "sector":
        msg = f"by: {metric} is not summed into sectors; use carrier or bus_carrier"
        raise ChartRenderError(msg)
    if form == "stacked" and params.relative in ("change", "percent_change"):
        msg = (
            "relative: the stacked form draws absolute values or shares; the "
            "delta form draws the change"
        )
        raise ChartRenderError(msg)
    if form in ("delta", "dots") and params.relative == "share":
        msg = (
            f"relative: share is the stacked form's; the {form} form draws "
            "values or changes"
        )
        raise ChartRenderError(msg)
    if form == "lines":
        if metric in STATIC_METRICS or metric == "emissions":
            msg = (
                f"{metric} has no time axis; the lines form draws a "
                "time-resolved metric"
            )
            raise ChartRenderError(msg)
        if params.panels is not None:
            msg = "panels: the lines form draws one panel; filter to one bus carrier"
            raise ChartRenderError(msg)
    if form == "dots" and params.panels is not None:
        msg = "panels: the dots form lists every row on one axis; leave panels unset"
        raise ChartRenderError(msg)


def _reference(wanted: str | None, records: Sequence[Path], networks: list[str]) -> str:
    """The network changes are taken against: the one `wanted` names by path
    or display name, else the first."""
    if wanted is None:
        return networks[0]
    if wanted in networks:
        return wanted
    # the store reads the app's settings: imported when a name is looked up
    from pypsa_app.backend.services.networks.store import (  # noqa: PLC0415
        network_name,
    )

    for record, network in zip(records, networks, strict=True):
        if network_name(record, network) == wanted:
            return network
    msg = f"reference: {wanted!r} is none of the chart's networks"
    raise ChartRenderError(msg)


# Setting the networks against each other.


def _network_notes(measured: list[Measured], networks: list[str]) -> list[str]:
    """Each network's notes; one said of every network is said once."""
    counts: dict[str, int] = {}
    for m in measured:
        for note in dict.fromkeys(m.notes):
            counts[note] = counts.get(note, 0) + 1
    shared = [n for n, k in counts.items() if k == len(measured)]
    own = [
        f"{short_name(network)}: {note}"
        for network, m in zip(networks, measured, strict=True)
        for note in dict.fromkeys(m.notes)
        if note not in shared
    ]
    return [*shared, *own]


def _assemble(
    measured: list[Measured], networks: list[str], notes: list[str]
) -> tuple[pd.DataFrame, dict[str, str | None]]:
    """Every network's rows in one `[network, panel, group, sector, value]`
    frame, and each panel's unit, which every network must share."""
    frames = [m.rows.assign(network=n) for m, n in zip(measured, networks, strict=True)]
    frame = pd.concat(frames, ignore_index=True)
    if frame.empty:
        msg = "the statistic is empty on every network; nothing to compare"
        raise ChartRenderError(msg)
    units: dict[str, str | None] = {}
    for panel in dict.fromkeys(frame["panel"]):
        seen = {m.units.get(panel) for m in measured if panel in m.units}
        named = {u for u in seen if u}
        shared = common_energy_unit(named)
        if shared is not None:
            named = {shared}
        if len(named) > 1:
            msg = (
                f"the networks measure {panel or 'the statistic'} in different "
                f"units ({', '.join(sorted(named))}); compare networks of one "
                "currency and unit"
            )
            raise ChartRenderError(msg)
        units[str(panel)] = named.pop() if named else None
    empty = [n for n, m in zip(networks, measured, strict=True) if m.rows.empty]
    if empty:
        notes.append(f"nothing to draw on {', '.join(short_name(n) for n in empty)}")
    return frame[["network", "panel", "group", "sector", "value"]], units


def _keep_sectors(
    frame: pd.DataFrame, params: CompareQuery, measured: list[Measured]
) -> pd.DataFrame:
    """Only the sectors `params.sector` names."""
    del measured
    if not params.sector:
        return frame
    kept = frame[frame["sector"].isin(params.sector)]
    if kept.empty:
        msg = f"sector: no {', '.join(params.sector)} in any network"
        raise ChartRenderError(msg)
    return kept


def _group_dimension(params: CompareQuery) -> str:
    if params.by == "none":
        return NETWORK
    if params.by == "carrier" and params.metric == "prices":
        return "bus_carrier"
    return params.by


def _weights(
    params: CompareQuery, profiles: list[RecordProfile]
) -> dict[str, float] | None:
    """What ranks a price's rows when only some are kept: the load each bus
    carrier serves over the set; None ranks by the values themselves."""
    if params.metric != "prices":
        return None
    load: dict[str, float] = {}
    for profile in profiles:
        for b in profile.bus_carriers:
            load[b.name] = load.get(b.name, 0.0) + abs(b.load or 0.0)
    return load


def _fold(
    frame: pd.DataFrame,
    params: CompareQuery,
    form: str,
    notes: list[str],
    weights: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Per panel, the `fold` largest groups of each side kept and the rest
    summed as Other (the dots form leaves them out: a price is not summed).

    A group's size is its largest magnitude in any one network, so a carrier
    that matters in two scenarios of six keeps its name beside ones present
    in all six. The supply side (a group whose total is positive) and the
    withdrawal side are folded apart, each keeping `fold` groups: the loads
    of a balance then never use up the slots of what serves them. A group
    under `NOISE` of the panel's largest is solver residue (a balance that
    nets to 1e-8), not a group: it is left out first, never drawn or summed
    into Other. Prices rank by the load each bus carrier serves, one side.
    """
    if params.by in ("sector", "cost_type", "none"):
        return frame
    parts: list[pd.DataFrame] = []
    for panel, part in frame.groupby("panel", sort=False):
        size = part.groupby("group")["value"].apply(lambda v: v.abs().max())
        where = f"{panel}: " if panel else ""
        if weights is not None:
            size = size.index.to_series().map(lambda g: weights.get(str(g), 0.0))
            sides = [list(size.sort_values(ascending=False).index)]
        else:
            noise = size[size < NOISE * size.max()].index
            if len(noise):
                notes.append(f"{where}{len(noise)} groups left out, float noise")
                part = part[~part["group"].isin(noise)]  # noqa: PLW2901 narrowed
                size = size.drop(noise)
            supply = part.groupby("group")["value"].sum() >= 0
            ranked = list(size.sort_values(ascending=False).index)
            sides = [
                [g for g in ranked if supply[g]],
                [g for g in ranked if not supply[g]],
            ]
        kept: set[object] = set()
        for ranked in sides:
            if len(ranked) <= params.fold + 1:
                kept.update(ranked)
            else:
                kept.update(ranked[: params.fold])
        rest = part[~part["group"].isin(kept)]
        folded = len(size) - len(kept)
        if not folded:
            parts.append(part)
            continue
        if form in ("dots",) or params.metric in INTENSIVE:
            notes.append(f"{where}{folded} smaller groups left out")
            parts.append(part[part["group"].isin(kept)])
            continue
        notes.append(f"{where}{folded} smaller groups summed as {FOLDED}")
        pooled = rest.groupby("network", sort=False, as_index=False)["value"].sum()
        pooled = pooled.assign(panel=panel, group=FOLDED, sector=OTHER)
        parts.extend([part[part["group"].isin(kept)], pooled])
    return pd.concat(parts, ignore_index=True)[
        ["network", "panel", "group", "sector", "value"]
    ]


def _order(frame: pd.DataFrame, dimension: str) -> list[str]:
    """Groups in stacking order: sectors as the vocabulary orders them, others
    largest first, Other last."""
    groups = list(dict.fromkeys(str(g) for g in frame["group"]))
    if dimension == "sector":
        return [s for s in SECTOR_OPTIONS if s in groups] + [
            g for g in groups if g not in SECTOR_OPTIONS
        ]
    if dimension == "cost_type":
        return [g for g in (CAPITAL, OPERATIONAL) if g in groups]
    size = frame.groupby("group")["value"].apply(lambda v: v.abs().sum())
    ranked = [str(g) for g in size.sort_values(ascending=False).index]
    return [g for g in ranked if g != FOLDED] + ([FOLDED] if FOLDED in ranked else [])


def _groups(frame: pd.DataFrame, dimension: str) -> Groups:
    return Groups(_order(frame, dimension), dimension)


def _one_unit(units: dict[str, str | None]) -> str | None:
    named = {u for u in units.values() if u}
    return named.pop() if len(named) == 1 else None


def _draw(  # noqa: PLR0913, PLR0917 the assembled frame and how to draw it
    form: str,
    params: CompareQuery,
    frame: pd.DataFrame,
    units: dict[str, str | None],
    networks: list[str],
    reference: str,
    dimension: str,
    notes: list[str],
) -> tuple[Drawn, pd.DataFrame, dict[str, str | None]]:
    """The chart for `form`, the frame it drew and its panels' units."""
    if form == "dots":
        return _dot_rows(frame, units, networks, reference, params, dimension, notes)
    totals = {
        (str(p), str(n)): float(v)
        for (p, n), v in frame.groupby(["panel", "network"], sort=False)["value"]
        .sum()
        .items()
    }
    if form == "stacked" and params.relative == "share":
        frame, units = _shares(frame, units)
    if form == "delta":
        frame, units = _changes(frame, units, networks, reference, params.relative)
        if reference != networks[0]:
            notes.append(f"changes against {short_name(reference)}")
    panels = list(dict.fromkeys(str(p) for p in frame["panel"]))
    if params.panels is not None:
        panels = _panel_order(_live_panels(frame, panels, notes), params.panels)
    drawn: list[tuple[str, Drawn]] = []
    for panel in panels:
        part = frame[frame["panel"] == panel]
        bridge = (
            {n: totals[(panel, n)] for n in networks if (panel, n) in totals}
            if form == "delta" and params.relative != "percent_change"
            else None
        )
        drawn.append(
            (
                panel,
                _bars(
                    form,
                    part,
                    units.get(panel),
                    networks,
                    reference,
                    dimension,
                    bridge,
                    notes,
                    balance=params.metric == "energy_balance",
                ),
            )
        )
    if params.panels is None:
        return drawn[0][1], frame, units
    columns = 2 if len(networks) >= _WIDE_PANELS_FROM else 3
    dimension_of_panels = "sector" if params.panels == "sector" else "bus_carrier"
    return panelled(drawn, dimension_of_panels, columns=columns), frame, units


def _live_panels(frame: pd.DataFrame, panels: list[str], notes: list[str]) -> list[str]:
    """The panels with more than float noise in them: a panel whose largest
    value is under `NOISE` of the largest anywhere is left out, and noted."""
    largest = {
        p: float(frame.loc[frame["panel"] == p, "value"].abs().max()) for p in panels
    }
    top = max(largest.values(), default=0.0)
    live = [p for p in panels if largest[p] > NOISE * top]
    dropped = [p for p in panels if p not in live]
    if dropped:
        notes.append(f"{', '.join(dropped)} left out: nothing above float noise")
    return live or panels


def _panel_order(panels: list[str], by: str) -> list[str]:
    if by != "sector":
        return panels
    return [s for s in SECTOR_OPTIONS if s in panels] + [
        p for p in panels if p not in SECTOR_OPTIONS
    ]


def _bars(  # noqa: PLR0913, PLR0917 one panel's frame and how to draw it
    form: str,
    part: pd.DataFrame,
    unit: str | None,
    networks: list[str],
    reference: str,
    dimension: str,
    totals: dict[str, float] | None,
    notes: list[str],
    *,
    balance: bool = False,
) -> Drawn:
    """One panel's stacked bars, its stacked change, or its waterfall; a
    balance's bars carry no net total (its net is the losses)."""
    groups = _groups(part, dimension)
    # a group can gather rows of several sectors (capex of every sector)
    summed = part.groupby(["network", "group"], sort=False)["value"].sum()
    values = {(str(n), str(g)): float(v) for (n, g), v in summed.items()}
    if form == "stacked":
        return stacked(
            values, networks, groups, unit, totals=not balance, share=unit == "%"
        )
    others = [n for n in networks if n != reference]
    if len(others) == 1 and totals is not None:
        (other,) = others
        steps = [(g, values.get((other, g), 0.0)) for g in groups.names]
        steps = sorted(((g, d) for g, d in steps if d), key=lambda gd: -abs(gd[1]))
        drawn = waterfall(
            (reference, totals.get(reference, 0.0)),
            steps,
            (other, totals.get(other, 0.0)),
            groups,
            unit,
        )
        if drawn is not None:
            return drawn
        notes.append("a running total crosses zero, so the change is drawn stacked")
    return stacked(
        values,
        others,
        groups,
        unit,
        total_name=NET_CHANGE,
        totals=not balance,
    )


def _shares(
    frame: pd.DataFrame, units: dict[str, str | None]
) -> tuple[pd.DataFrame, dict[str, str | None]]:
    """Each value as a percentage of its scenario's own gross positive total."""

    def scaled(part: pd.DataFrame) -> pd.DataFrame:
        positive = part.loc[part["value"] > 0, "value"].sum()
        base = positive or part["value"].abs().sum()
        return part.assign(value=part["value"] / base * 100.0 if base else 0.0)

    out = pd.concat(
        [scaled(p) for _, p in frame.groupby(["network", "panel"], sort=False)],
        ignore_index=True,
    )
    return out, dict.fromkeys(units, "%")


def _changes(
    frame: pd.DataFrame,
    units: dict[str, str | None],
    networks: list[str],
    reference: str,
    relative: str,
) -> tuple[pd.DataFrame, dict[str, str | None]]:
    """Each scenario's value less the reference's, per panel and group; with
    `percent_change` in percent of the reference's net total."""
    parts: list[pd.DataFrame] = []
    for panel, part in frame.groupby("panel", sort=False):
        table = (
            part.pivot_table(
                index=["group", "sector"],
                columns="network",
                values="value",
                aggfunc="sum",
            )
            .reindex(columns=networks)
            .fillna(0.0)
        )
        base = table[reference]
        ref_total = float(base.sum())
        for network in networks:
            if network == reference:
                continue
            delta = table[network] - base
            if relative == "percent_change":
                delta = delta / abs(ref_total) * 100.0 if ref_total else delta * 0.0
            parts.append(
                delta.rename("value").reset_index().assign(network=network, panel=panel)
            )
    out = pd.concat(parts, ignore_index=True)[
        ["network", "panel", "group", "sector", "value"]
    ]
    # a change under float noise of the largest value (or of 100 %) is
    # summation order, not a difference: a 4e-9 t step on a 400 Mt bridge
    scale = 100.0 if relative == "percent_change" else float(frame["value"].abs().max())
    out = out[out["value"].abs() > NOISE * scale]
    if out.empty:
        msg = "no scenario differs from the reference in this statistic"
        raise ChartRenderError(msg)
    if relative == "percent_change":
        units = dict.fromkeys(units, "%")
    return out, units


def _dot_rows(
    frame: pd.DataFrame,
    units: dict[str, str | None],
    networks: list[str],
    reference: str,
    params: CompareQuery,
    dimension: str,
    notes: list[str],
) -> tuple[Drawn, pd.DataFrame, dict[str, str | None]]:
    """A row per group, a dot per scenario; rows ordered by the reference's
    value (or, for changes, the first scenario's change), largest on top."""
    summed = frame.groupby(["network", "group"], sort=False, as_index=False)["value"]
    summed = summed.mean() if params.metric in INTENSIVE else summed.sum()
    values = {
        (str(n), str(g)): float(v)
        for n, g, v in zip(
            summed["network"], summed["group"], summed["value"], strict=True
        )
    }
    unit = _one_unit(units)
    drawn_networks = list(networks)
    leader = reference
    if params.relative in ("change", "percent_change"):
        changed: dict[tuple[str, str], float] = {}
        for (network, group), value in values.items():
            if network == reference or (reference, group) not in values:
                continue
            base = values[(reference, group)]
            delta = value - base
            if params.relative == "percent_change":
                if not base:
                    continue
                delta = delta / abs(base) * 100.0
            changed[(network, group)] = delta
        values = changed
        drawn_networks = [n for n in networks if n != reference]
        leader = drawn_networks[0]
        if params.relative == "percent_change":
            unit = "%"
        if reference != networks[0]:
            notes.append(f"changes against {short_name(reference)}")
    if not values:
        msg = "nothing to compare: no group is measured on two of the networks"
        raise ChartRenderError(msg)
    lead = {g: v for (n, g), v in values.items() if n == leader}
    rows = sorted({g for _n, g in values}, key=lambda g: (-lead.get(g, -1e300), g))
    drawn = dots(
        values,
        drawn_networks,
        rows,
        dimension,
        unit,
        zero_line=params.relative != "absolute",
    )
    out = pd.DataFrame(
        [(n, g, v) for (n, g), v in values.items()],
        columns=["network", "group", "value"],
    )
    return drawn, out, {"": unit}


# The lines form.


def _lines(
    source: str,
    params: CompareQuery,
    profiles: list[RecordProfile],
    records: Sequence[Path],
    networks: list[str],
) -> ChartSpec:
    """One line per scenario: its values per snapshot sorted into a duration
    curve, or averaged per calendar month."""
    curves: dict[str, list[tuple[float | str, float]]] = {}
    unit: str | None = None
    notes: list[str] = []
    rows: list[tuple[str, str, float]] = []
    for profile, record, network in zip(profiles, records, networks, strict=True):
        series, unit_here = _series(params, profile, record, network)
        if series.empty:
            notes.append(f"{short_name(network)} has none of the bus carriers")
            continue
        unit = unit or unit_here
        if params.curve == "duration":
            ordered = sorted(series.dropna().to_numpy(), reverse=True)
            count = len(ordered)
            curves[network] = [
                (round(100.0 * (i + 0.5) / count, 4), float(v))
                for i, v in enumerate(ordered)
            ]
        else:
            months = series.groupby(series.index.month).mean()
            curves[network] = [
                (_MONTHS[int(m) - 1], float(v)) for m, v in months.items()
            ]
        rows.extend((network, str(x), v) for x, v in curves[network])
    categories = (
        None
        if params.curve == "duration"
        else [m for m in _MONTHS if any(x == m for c in curves.values() for x, _ in c)]
    )
    drawn = scenario_lines(
        curves,
        networks,
        unit,
        x_name="share of the year (%)",
        categories=categories,
    )
    frame = pd.DataFrame(rows, columns=["network", "x", "value"])
    return ChartSpec(
        source=source,
        form="lines",
        option=drawn.option,
        height=drawn.height,
        unit=unit,
        notes=notes,
        ordinal=_ordinal(profiles),
        data=chart_data(frame),
    )


def _series(
    params: CompareQuery, profile: RecordProfile, record: Path, network: str
) -> tuple[pd.Series, str | None]:
    """One network's metric per snapshot, summed over what the filters keep
    (an intensive metric must come down to one bus carrier)."""
    metric = params.metric
    if not profile.solved:
        msg = f"{network}: the network is not solved; {metric} reads its results"
        raise ChartRenderError(msg)
    period, _ = period_of(params.period, profile, network)
    present = present_bus_carriers(params.bus_carrier, profile)
    if present is not None and not present:
        return pd.Series(dtype=float), None
    if present is not None:
        params = params.model_copy(update={"bus_carrier": present})
    groupby = ["bus_carrier"] if metric == "prices" else ["bus_carrier", "carrier"]
    query = StatisticsQuery(
        metric=metric,
        networks=[network],
        groupby=groupby,
        groupby_time="mean" if metric == "prices" else "none",
        step="snapshot" if metric == "prices" else None,
        window=params.window,
        filters=StatisticsFilters(
            bus_carrier=params.bus_carrier,
            carrier=None if metric == "prices" else params.carrier,
            components=None if metric == "prices" else params.components,
        ),
        **({"direction": params.direction} if params.direction else {}),
    )
    result = compute_statistics(query, [record])
    frame = result.frame
    if period is not None and "period" in frame:
        frame = frame[frame["period"].astype(str) == str(period)]
    time = next((c for c in TIME_COLUMNS if c in frame), None)
    if time is None or frame.empty:
        msg = f"{network}: {metric} has no values per snapshot to draw"
        raise ChartRenderError(msg)
    if (
        metric in INTENSIVE
        and not (frame["bus_carrier"] == frame["bus_carrier"].iloc[0]).all()
    ):
        found = ", ".join(sorted(str(b) for b in frame["bus_carrier"].unique())[:6])
        msg = (
            f"{metric} differs per bus carrier ({found}); filter bus_carrier to "
            "one for the lines form"
        )
        raise ChartRenderError(msg)
    series = frame.groupby(time)["value"].sum()
    series.index = pd.to_datetime(series.index)
    unit = result.unit
    if metric in COSTS or metric in ("prices", "market_value"):
        unit = priced(unit, [record])
    if metric in FLOWS and unit is None:
        unit = "MW"
    return series, unit


def _ordinal(profiles: list[RecordProfile]) -> bool:
    """Whether the scenarios are planning horizons, one each and rising."""
    horizons = [p.horizon for p in profiles]
    if any(h is None for h in horizons):
        return False
    known = cast("list[int]", horizons)
    return len(set(known)) == len(known) and known == sorted(known)


SOURCE = CompareSource()
