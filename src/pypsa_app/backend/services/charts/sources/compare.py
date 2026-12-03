"""The `compare` source: one metric across two to twelve members, as a table."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    MAX_SERIES,
    ChartLint,
    ChartPayload,
    CompareChart,
    Encoding,
)
from pypsa_app.backend.schemas.compare_rules import compare_refusals
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.encoding import (
    OTHER,
    VALUE,
    check_facet_column,
    fold_series,
    table_data,
)
from pypsa_app.backend.services.charts.limits import (
    MAX_PANELS,
    require_within_row_limit,
)
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.sectors import SECTORS
from pypsa_app.backend.services.charts.sources.compare_measure import (
    Member,
    measure_query,
    members_of,
    ordinal,
    require_same_unit,
)
from pypsa_app.backend.services.charts.sources.compare_scorecard import scorecard
from pypsa_app.backend.services.charts.titles import default_title
from recordstats import METRICS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.services.charts.bind import Bound
    from pypsa_app.backend.services.charts.sources.compare_measure import (
        Measured,
        Time,
    )

__all__ = ["SOURCE", "CompareSource", "waterfall_crosses_zero"]

NETWORK: Final = "network"
CHANGE: Final = "change"
PERCENT: Final = "%"
CROSSES_ZERO: Final = "the bridge would cross zero; drawn as stacked change"
CHANGE_MODES: Final = ("change", "percent_change")
_NOISE: Final = 1e-9


def waterfall_crosses_zero(start: float, steps: Sequence[float]) -> bool:
    """Whether the running total from `start` through `steps` crosses zero."""
    floor = _NOISE * max([1.0, abs(start), *(abs(step) for step in steps)])
    side = _sign(start, floor)
    total = start
    for step in steps:
        total += step
        now = _sign(total, floor)
        if now == 0:
            continue
        if side not in (0, now):
            return True
        side = now
    return False


def _sign(value: float, floor: float) -> int:
    return int(value > floor) - int(value < -floor)


class CompareSource:
    """One metric measured in every member, drawn in one of the compare forms."""

    name: Final = "compare"
    binds: Final = "records"

    def render(self, definition: CompareChart, bound: Bound) -> ChartPayload:
        """Measure the members and lay them out as the definition's form."""
        network_ids = list(bound.locals)
        records = list(bound.locals.values())
        query = definition.query
        members = members_of(records, network_ids, query.period)
        if definition.facet == "horizon" and any(m.horizon is None for m in members):
            lacking = next(m.id for m in members if m.horizon is None)
            msg = f"facet 'horizon' needs a horizon on every member; {lacking} has none"
            raise UnprocessableError(msg)
        reference = _reference(definition, network_ids)
        if definition.form == "scorecard":
            payload = scorecard(members, reference)
        elif definition.form == "lines":
            payload = _lines(definition, members)
        else:
            payload = _grouped(definition, members, reference)
        return payload.model_copy(
            update={"reference": reference, "ordinal": ordinal(members)}
        )

    def title(self, definition: CompareChart) -> str:
        """The scorecard's "Headline indicators", the lines' curve, else generic."""
        if definition.form == "scorecard":
            return "Headline indicators"
        if definition.form == "lines":
            curve = (
                "by month" if definition.query.curve == "monthly" else "duration curve"
            )
            return default_title(definition, suffix=curve)
        return default_title(definition)

    def lint(self, definition: CompareChart, payload: ChartPayload) -> ChartLint:
        """The table's counts, with the members, reference and refused forms."""
        refused = ", ".join(
            f"{form} ({why})" for form, why in compare_refusals(definition).items()
        )
        note = (
            f"compare: {len(definition.networks)} members, reference "
            f"{payload.reference}; forms this query cannot take: {refused or 'none'}"
        )
        return table_lint(payload, definition.facet, [note])

    def check(self, definition: CompareChart) -> None:
        """Refuse a facet that is no dimension to split by."""
        check_facet_column(definition.facet)


def _reference(definition: CompareChart, network_ids: Sequence[str]) -> str:
    asked = definition.query.reference
    return PurePosixPath(asked).as_posix() if asked is not None else network_ids[0]


def _unit(members: Sequence[Member], measured: Sequence[Measured]) -> str | None:
    """The one unit the members that were measured state, 422 when they differ."""
    units = {m.id: x.unit for m, x in zip(members, measured, strict=True) if x.ran}
    require_same_unit(units, {m.id: m.record for m in members})
    return next(iter(units.values()), None)


def _notes(measured: Sequence[Measured]) -> list[str]:
    """What each member says of itself, then the engine's notes once."""
    own = (n for x in measured for n in x.notes)
    engine = (n for x in measured for n in x.engine_notes)
    return list(dict.fromkeys([*own, *engine]))


# Stacked, delta and dots.


def _grouped(
    definition: CompareChart, members: Sequence[Member], reference: str
) -> ChartPayload:
    query = definition.query
    measured = [measure_query(m, query) for m in members]
    unit = _unit(members, measured)
    notes = _notes(measured)
    group = None if query.by == "none" else query.by
    facet = definition.facet
    frame = _long(members, measured, group, facet, METRICS[query.metric].additive)
    if definition.fold is not None and group is not None:
        frame, folded = fold_series(
            frame,
            group,
            definition.fold,
            rank_within=NETWORK,
            drop_rest=definition.form == "dots" or not METRICS[query.metric].additive,
        )
        notes.extend([folded] if folded else [])
    form = definition.form
    ids = [m.id for m in members]
    if form == "stacked":
        frame, unit = _stacked(frame, query.relative, unit, notes)
    elif form == "delta" or query.relative in CHANGE_MODES:
        frame = _changes(frame, group, facet, reference, query.relative)
        if (
            form == "delta"
            and len(ids) == 2  # noqa: PLR2004
            and facet is None
            and query.relative != "percent_change"
        ):
            _bridge(frame, notes)
        unit = PERCENT if query.relative == "percent_change" else unit
    frame = _ordered(frame, definition, ids, group, facet, reference)
    _require_drawable(frame, group, facet, form)
    enc = Encoding(
        x=(group if form == "dots" else NETWORK),
        series=(NETWORK if form == "dots" else group),
        facet=facet,
    )
    used = {
        str(v)
        for col in (group, facet)
        if col == "carrier"
        for v in frame[col].unique()
        if v != OTHER
    }
    return ChartPayload(
        data=table_data(frame, enc),
        unit=unit,
        notes=notes,
        carriers=carrier_styles([m.record for m in members], used),
    )


def _long(
    members: Sequence[Member],
    measured: Sequence[Measured],
    group: str | None,
    facet: str | None,
    additive: bool,  # noqa: FBT001
) -> pd.DataFrame:
    """One row per member, group and facet, summed or averaged."""
    parts = []
    for member, x in zip(members, measured, strict=True):
        part = x.rows.assign(**{NETWORK: member.id})
        if facet == "horizon":
            part = part.assign(horizon=str(member.horizon))
        parts.append(part)
    keys = [NETWORK, *(c for c in (group, facet) if c is not None)]
    data = pd.concat(parts, ignore_index=True)
    if data.empty:
        return pd.DataFrame({c: [] for c in [*keys, VALUE]})
    grouped = data.groupby(keys, sort=False, as_index=False)[VALUE]
    return grouped.sum(min_count=1) if additive else grouped.mean()


def _stacked(
    frame: pd.DataFrame, relative: str, unit: str | None, notes: list[str]
) -> tuple[pd.DataFrame, str | None]:
    if relative != "share":
        return frame, unit
    negative = frame[VALUE] < 0
    if negative.any():
        notes.append(f"{int(negative.sum())} negative rows dropped from the shares")
    kept = frame[~negative].copy()
    total = kept.groupby(NETWORK)[VALUE].transform("sum")
    kept = kept[total > 0]
    kept[VALUE] = kept[VALUE] / total[total > 0] * 100
    return kept.reset_index(drop=True), PERCENT


def _changes(
    frame: pd.DataFrame,
    group: str | None,
    facet: str | None,
    reference: str,
    relative: str,
) -> pd.DataFrame:
    """Each other member's rows with `change` against the reference's."""
    rest = [c for c in (group, facet) if c is not None]
    marker = "_all"
    framed = frame if rest else frame.assign(**{marker: ""})
    index = rest or [marker]
    base = framed[framed[NETWORK] == reference].set_index(index)[VALUE]
    total = float(base.sum())
    out = []
    for member in dict.fromkeys(framed[NETWORK]):
        if member == reference:
            continue
        mine = framed[framed[NETWORK] == member].set_index(index)[VALUE]
        keys = mine.index.union(base.index, sort=False)
        change = mine.reindex(keys, fill_value=0.0) - base.reindex(keys, fill_value=0.0)
        part = pd.DataFrame(
            {
                VALUE: mine.reindex(keys, fill_value=0.0),
                CHANGE: change,
            }
        ).reset_index()
        part.insert(0, NETWORK, member)
        out.append(part)
    if not out:
        return pd.DataFrame({c: [] for c in [NETWORK, *rest, VALUE, CHANGE]})
    data = pd.concat(out, ignore_index=True)
    noise = _NOISE * max(1.0, float(data[VALUE].abs().max()))
    data[CHANGE] = data[CHANGE].mask(data[CHANGE].abs() < noise, 0.0)
    if relative == "percent_change":
        data[CHANGE] = data[CHANGE] / abs(total) * 100 if total != 0 else float("nan")
    if not rest:
        data = data.drop(columns=marker)
    return data[[NETWORK, *rest, VALUE, CHANGE]]


def _bridge(changes: pd.DataFrame, notes: list[str]) -> None:
    """Note a two-member bridge whose running total would cross zero."""
    if changes.empty:
        return
    start = float(changes[VALUE].sum() - changes[CHANGE].sum())
    steps = sorted(changes[CHANGE].dropna(), key=abs, reverse=True)
    if waterfall_crosses_zero(start, steps):
        notes.append(CROSSES_ZERO)


def _group_rank(
    frame: pd.DataFrame, group: str | None, key: str, *, by_sector: bool
) -> dict[str, int]:
    """Groups in `SECTORS` order for sectors, else by peak value, `Other` last."""
    if group is None or frame.empty:
        return {}
    names = list(dict.fromkeys(frame[group]))
    if by_sector:
        sectors = {name: i for i, name in enumerate(SECTORS)}
        names.sort(key=lambda n: sectors.get(str(n), len(sectors)))
    else:
        peaks = frame.groupby([group, NETWORK])[key].sum().abs()
        peak = peaks.groupby(level=group).max()
        names.sort(key=lambda n: -float(peak[n]))
    names.sort(key=lambda n: n == OTHER)
    return {str(n): i for i, n in enumerate(names)}


def _ordered(
    frame: pd.DataFrame,
    definition: CompareChart,
    ids: Sequence[str],
    group: str | None,
    facet: str | None,
    reference: str,
) -> pd.DataFrame:
    """Rows in member order, then group order."""
    if frame.empty:
        return frame
    query = definition.query
    form = definition.form
    key = CHANGE if CHANGE in frame.columns else VALUE
    if form == "dots" and group is not None:
        rank = _dots_rank(frame, group, reference, query.relative, ids)
    else:
        rank = _group_rank(frame, group, key, by_sector=query.by == "sector")
    member_at = {m: i for i, m in enumerate(ids)}
    frame = frame.assign(
        _m=frame[NETWORK].map(member_at),
        _g=frame[group].map(lambda n: rank[str(n)]) if group else 0,
        _f=frame[facet].map({v: i for i, v in enumerate(dict.fromkeys(frame[facet]))})
        if facet
        else 0,
    )
    by = ["_f", "_g", "_m"] if form == "dots" else ["_m", "_f", "_g"]
    frame = frame.sort_values(by, kind="stable")
    if (
        form == "delta"
        and len(ids) == 2  # noqa: PLR2004 the two-member bridge
        and facet is None
        and query.relative != "percent_change"
    ):
        frame = frame.sort_values(
            CHANGE, key=lambda s: s.abs(), ascending=False, kind="stable"
        )
    return frame.drop(columns=["_m", "_g", "_f"]).reset_index(drop=True)


def _dots_rank(
    frame: pd.DataFrame,
    group: str,
    reference: str,
    relative: str,
    ids: Sequence[str],
) -> dict[str, int]:
    """Groups by the reference's value, or the first drawn member's change."""
    names = list(dict.fromkeys(frame[group]))
    if relative in CHANGE_MODES:
        first = next(m for m in ids if m != reference)
        sort_on = frame[frame[NETWORK] == first].set_index(group)[CHANGE]
    else:
        sort_on = frame[frame[NETWORK] == reference].set_index(group)[VALUE]
    names.sort(key=lambda n: -float(sort_on.get(n, 0.0)))
    names.sort(key=lambda n: n == OTHER)
    return {str(n): i for i, n in enumerate(names)}


def _require_drawable(
    frame: pd.DataFrame, group: str | None, facet: str | None, form: str
) -> None:
    require_within_row_limit(len(frame))
    if group is not None and form != "dots" and frame[group].nunique() > MAX_SERIES:
        msg = (
            f"{frame[group].nunique()} series on {group!r} exceed the "
            f"{MAX_SERIES} a chart draws; set fold or filter to fewer values"
        )
        raise UnprocessableError(msg)
    if facet is not None and frame[facet].nunique() > MAX_PANELS:
        msg = (
            f"{frame[facet].nunique()} panels by {facet!r} exceed the "
            f"{MAX_PANELS} a chart draws; filter to fewer values"
        )
        raise UnprocessableError(msg)


# The lines form.


def _lines(definition: CompareChart, members: Sequence[Member]) -> ChartPayload:
    query = definition.query
    monthly = query.curve == "monthly"
    time: Time = "month" if monthly else "snapshot"
    measured = [measure_query(m, query, time) for m in members]
    unit = _unit(members, measured)
    additive = METRICS[query.metric].additive
    parts = []
    for member, x in zip(members, measured, strict=True):
        if x.rows.empty:
            continue
        grouped = x.rows.groupby(time, sort=False, as_index=False)[VALUE]
        series = grouped.sum(min_count=1) if additive else grouped.mean()
        parts.append(series.assign(**{NETWORK: member.id}))
    columns = [NETWORK, time, VALUE]
    if parts:
        frame = pd.concat(parts, ignore_index=True)[columns]
    else:
        frame = pd.DataFrame({c: [] for c in columns})
    require_within_row_limit(len(frame))
    enc = Encoding(x=time, series=NETWORK, time=not monthly)
    return ChartPayload(data=table_data(frame, enc), unit=unit, notes=_notes(measured))


SOURCE = CompareSource()
