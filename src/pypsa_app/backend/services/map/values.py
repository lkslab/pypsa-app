"""One map source's numbers: a statistic (`s:<metric>`) or an attribute.

An attribute source is spelled `a:<Component>.<attribute>`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import pandas as pd

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.network import MapSteps, MapTarget, SourceValuesResponse
from pypsa_app.backend.services.map.carriers import (
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.services.map.catalog import (
    BRANCH_COMPONENTS,
    attribute_signed,
    statistic_listed,
    statistic_query,
)
from pypsa_app.backend.utils.serializers import clean_float
from recordstats import (
    METRICS,
    STATIC_METRICS,
    ComponentNotFoundError,
    open_record,
)

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from recordstats import RecordReader, Step, StepAxis

__all__ = ["network_source_values", "parse_source"]

_SOURCE_FORM = "source must be 's:<statistic>' or 'a:<Component>.<attribute>'"


def parse_source(
    text: str,
) -> tuple[Literal["statistic"], str] | tuple[Literal["attribute"], str, str]:
    """`text` as `("statistic", metric)` or `("attribute", component, name)`.

    The first dot of an attribute reference splits component from name.
    """
    kind, _, rest = text.partition(":")
    if kind == "s" and rest:
        return "statistic", rest
    if kind == "a":
        component, dot, name = rest.partition(".")
        if dot and component and name:
            return "attribute", component, name
    raise UnprocessableError(_SOURCE_FORM)


def network_source_values(
    record_path: Path,
    bus_carrier: str | None,
    target: MapTarget,
    source: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> SourceValuesResponse:
    """`source` over the members of `target`, per step when it varies in time."""
    parsed = parse_source(source)
    with open_record(record_path) as reader:
        reader.require_flat()
        resolved = resolve_carrier(reader, bus_carrier)
        if parsed[0] == "statistic":
            return _statistic(
                reader, resolved, target, parsed[1], step=step, start=start, end=end
            )
        return _attribute(
            reader, target, parsed[1], parsed[2], step=step, start=start, end=end
        )


def _statistic(
    reader: RecordReader,
    resolved: str | None,
    target: MapTarget,
    metric: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> SourceValuesResponse:
    if metric not in METRICS or not statistic_listed(reader, metric, target):
        msg = f"statistic '{metric}' is not a map source"
        raise NotFoundError(msg)
    time_varying = metric not in STATIC_METRICS
    signed = METRICS[metric].signed
    if resolved is None:
        return SourceValuesResponse(
            unit=None,
            signed=signed,
            time_varying=time_varying,
            members=[],
            component=None,
            carrier=None,
            steps=None,
            values=[[]],
        )
    query = statistic_query(
        metric,
        target,
        resolved,
        step=reader.effective_step(step),
        start=start,
        end=end,
        is_datetime=reader.snapshot_is_timestamp,
    )
    answer = reader.statistics(query)
    frame = _collapse(reader, answer.frame, metric, target, resolved)
    keys = ["bus", "carrier"] if target == "bus" else ["component", "name"]
    stepped = reader.steps(step, start, end) if time_varying else None
    index = frame[keys].drop_duplicates().sort_values(keys)
    rows = list(index.itertuples(index=False, name=None))
    if stepped is None:
        values = [_static_row(frame, keys, rows)]
    else:
        values = _stepped_rows(frame, keys, rows, stepped)
    first = [row[0] for row in rows]
    second = [row[1] for row in rows]
    return SourceValuesResponse(
        unit=answer.unit,
        signed=signed,
        time_varying=time_varying,
        members=first if target == "bus" else second,
        component=first if target == "branch" else None,
        carrier=second if target == "bus" else None,
        steps=(
            None
            if stepped is None
            else MapSteps(start=stepped.start, weight=stepped.weight)
        ),
        values=values,
    )


def _collapse(
    reader: RecordReader,
    frame: pd.DataFrame,
    metric: str,
    target: MapTarget,
    resolved: str,
) -> pd.DataFrame:
    """`frame` over the drawn members only, one row per member (and step)."""
    if target == "bus":
        keys = ["bus", "carrier"]
        frame = frame[~frame["carrier"].isin(transmission_carriers(reader, resolved))]
    else:
        keys = ["component", "name"]
        drawn = reader.transmission_branches(resolved)[["component", "name"]]
        frame = frame.merge(drawn.drop_duplicates(), on=keys, how="inner")
    by = [*keys, *(["step"] if "step" in frame.columns else [])]
    agg = "sum" if METRICS[metric].additive else "mean"
    return frame.groupby(by, as_index=False)["value"].agg(agg)


def _static_row(
    frame: pd.DataFrame, keys: list[str], rows: list[tuple[str, str]]
) -> list[float | None]:
    if not rows:
        return []
    column = frame.set_index(keys)["value"]
    return [clean_float(column.get(row)) for row in rows]


def _label_key(value: object) -> object:
    return pd.Timestamp(value) if not isinstance(value, int | float) else int(value)


def _step_labels(stepped: StepAxis) -> dict[object, str]:
    """The label of each engine bucket, keyed by its first snapshot."""
    if stepped.step == "all":
        return {}
    return {
        _label_key(first): label
        for first, label in zip(stepped.first, stepped.start, strict=True)
    }


def _stepped_rows(
    frame: pd.DataFrame,
    keys: list[str],
    rows: list[tuple[str, str]],
    stepped: StepAxis,
) -> list[list[float | None]]:
    """One row per step label, one column per member, 0 where the engine has none."""
    steps = stepped.start
    if not rows:
        return [[] for _ in steps]
    if "step" in frame.columns:
        labels = _step_labels(stepped)
        frame = frame.assign(step=[labels.get(_label_key(v)) for v in frame["step"]])
        frame = frame.dropna(subset=["step"])
    else:
        frame = frame.assign(step=steps[0] if steps else None)
    # `pivot` keeps a NaN value, which `pivot_table` would drop to a zero.
    pivot = frame.pivot(index=keys, columns="step", values="value")  # noqa: PD010
    index = pd.MultiIndex.from_tuples(rows, names=keys)
    dense = pivot.reindex(index=index, columns=steps, fill_value=0.0)
    return [[clean_float(v) for v in column] for column in dense.to_numpy().T]


def _attribute(
    reader: RecordReader,
    target: MapTarget,
    component: str,
    name: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> SourceValuesResponse:
    allowed = ("Bus",) if target == "bus" else BRANCH_COMPONENTS
    if component not in allowed or component not in reader.components:
        msg = f"Component '{component}' not found"
        raise ComponentNotFoundError(msg)
    resolved = reader.resolve_attribute(component, name)
    if resolved.dtype != "numeric":
        msg = f"source '{name}' is categorical and has no values to draw"
        raise UnprocessableError(msg)
    read = reader.attribute_values(component, name, step=step, start=start, end=end)
    return SourceValuesResponse(
        unit=resolved.unit,
        signed=attribute_signed(reader, component, name, resolved),
        time_varying=resolved.time_varying,
        members=read.members,
        component=[component] * len(read.members) if target == "branch" else None,
        carrier=None,
        steps=(
            None
            if read.steps is None
            else MapSteps(start=read.steps.start, weight=read.steps.weight)
        ),
        values=[[clean_float(v) for v in row] for row in read.values],  # noqa: PD011
    )
