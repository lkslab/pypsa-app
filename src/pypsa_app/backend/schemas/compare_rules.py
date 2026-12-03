"""The compare variant's rules over its own fields."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.chart_inputs import normalized_path
from recordstats import STATIC_METRICS

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import CompareChart, CompareQuery

__all__ = ["check_compare_rules", "compare_refusals"]


def compare_refusals(definition: CompareChart) -> dict[str, str]:
    """Each compare form this query cannot take, with the reason."""
    refusals: dict[str, str] = {}
    for form in definition.FORMS:
        reason = _form_refusal(definition, form)
        if reason is not None:
            refusals[form] = reason
    return refusals


def _form_refusal(definition: CompareChart, form: str) -> str | None:
    relative = definition.query.relative
    if relative == "share" and form != "stacked":
        return "relative 'share' suits the 'stacked' form only"
    if relative in ("change", "percent_change") and form not in ("delta", "dots"):
        return f"relative {relative!r} suits the 'delta' and 'dots' forms only"
    if form in ("lines", "scorecard") and relative != "absolute":
        return f"form {form!r} takes relative 'absolute' only, not {relative!r}"
    if form in ("lines", "scorecard") and definition.fold is not None:
        return f"form {form!r} refuses fold"
    facet = definition.facet
    if facet is not None and (
        form in ("dots", "lines", "scorecard")
        or (form == "delta" and facet == "horizon")
    ):
        return f"form {form!r} refuses facet {facet!r}"
    check = {"lines": _lines_refusal, "scorecard": _scorecard_refusal}.get(form)
    return check(definition) if check else None


def _changed_fields(query: CompareQuery) -> set[str]:
    """Query fields set off their default, so a dumped definition reads as given."""
    fields = type(query).model_fields
    return {f for f, info in fields.items() if getattr(query, f) != info.default}


def _scorecard_refusal(definition: CompareChart) -> str | None:
    kept = {"reference", "period", "relative"}
    ignored = sorted(_changed_fields(definition.query) - kept)
    if not ignored:
        return None
    return f"form 'scorecard' reads fixed indicators; it takes no {ignored}"


def _lines_refusal(definition: CompareChart) -> str | None:
    query = definition.query
    if query.metric in STATIC_METRICS:
        return (
            f"form 'lines' needs a metric over time; {query.metric!r} is in "
            "STATIC_METRICS"
        )
    bus = query.bus_carrier
    buses = [bus] if isinstance(bus, str) else (bus or [])
    if query.metric == "prices" and len(buses) != 1:
        return "form 'lines' with 'prices' needs exactly one bus_carrier"
    return None


def check_compare_rules(definition: CompareChart) -> None:
    """Raise `ValueError` naming the first rule the compare definition breaks."""
    query = definition.query
    refusal = compare_refusals(definition).get(definition.form)
    if refusal is not None:
        raise ValueError(refusal)
    if "curve" in _changed_fields(query) and definition.form != "lines":
        msg = f"curve works on the 'lines' form, not {definition.form!r}"
        raise ValueError(msg)
    if query.direction is not None and query.metric != "energy_balance":
        msg = f"direction works on the 'energy_balance' metric, not {query.metric!r}"
        raise ValueError(msg)
    if query.by == "cost_type" and query.metric != "system_cost":
        msg = f"by 'cost_type' works on the 'system_cost' metric, not {query.metric!r}"
        raise ValueError(msg)
    if definition.facet is not None and definition.facet == query.by:
        msg = f"facet {definition.facet!r} repeats query.by; split by something else"
        raise ValueError(msg)
    members = {normalized_path(p) for p in definition.networks}
    for key in definition.labels or {}:
        if normalized_path(key) not in members:
            msg = f"labels key {key!r} is not one of the networks"
            raise ValueError(msg)
    if query.reference is not None and normalized_path(query.reference) not in members:
        msg = f"query.reference {query.reference!r} is not one of the networks"
        raise ValueError(msg)
