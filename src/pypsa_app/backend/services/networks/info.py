"""A network record's headline facts: axes, component counts, `n.meta` and facets."""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any, TypedDict

import pandas as pd

from pypsa_app.backend.utils.serializers import is_nonfinite_float, sanitize_metadata
from recordstats.views import RecordSQL, quoted, record_sql

if TYPE_CHECKING:
    from pathlib import Path


class RecordInfo(TypedDict):
    """A record's headline facts: axes, component counts, `n.meta` and facets."""

    dimensions: dict[str, Any]
    components_count: dict[str, int]
    meta: dict[str, Any]
    facets: dict[str, Any] | None


def _axis_info(idx: pd.Index) -> dict[str, Any]:
    """Count, and for a timestamp axis start, end and inferred freq."""
    info: dict[str, Any] = {"count": len(idx)}
    if len(idx) and isinstance(idx, pd.DatetimeIndex):
        info["start"] = idx[0].isoformat()
        info["end"] = idx[-1].isoformat()
    if len(idx) >= 3 and isinstance(idx, pd.DatetimeIndex):  # noqa: PLR2004
        with contextlib.suppress(ValueError, TypeError):
            info["freq"] = pd.infer_freq(idx)
    return info


def _plain(value: object) -> object:
    """A numpy scalar as its Python value."""
    return value.item() if hasattr(value, "item") else value


def _carrier_facets(sql: RecordSQL) -> dict[str, dict[str, Any]]:
    """Each carrier a bus uses, with the finite attributes its Carrier row sets."""
    if "Bus" not in sql.components:
        return {}
    bus_view = sql.static("Bus")
    if "carrier" not in sql.static_columns("Bus"):
        return {}
    used = sql.query(
        f'SELECT DISTINCT carrier FROM "{bus_view}" WHERE carrier IS NOT NULL'  # noqa: S608
    )["carrier"]
    attributes: dict[str, dict[str, Any]] = {}
    if "Carrier" in sql.components:
        columns = list(sql.static_columns("Carrier"))
        frame = sql.query(
            f"SELECT name, {', '.join(f'{quoted(c)}' for c in columns)} "  # noqa: S608
            f'FROM "{sql.static("Carrier")}"'
        ).drop_duplicates("name")
        for row in frame.to_dict("records"):
            attributes[row["name"]] = {
                col: _plain(row[col])
                for col in columns
                if row[col] is not None and not is_nonfinite_float(row[col])
            }
    return {str(carrier): attributes.get(carrier, {}) for carrier in used}


def _countries(sql: RecordSQL) -> list[str]:
    if "Bus" not in sql.components or "country" not in sql.static_columns("Bus"):
        return []
    frame = sql.query(
        f'SELECT DISTINCT country FROM "{sql.static("Bus")}" '  # noqa: S608
        "WHERE country IS NOT NULL"
    )
    return sorted(str(c) for c in frame["country"])


def record_info(record_dir: Path) -> RecordInfo:
    """The headline facts of the record at `record_dir`, read lazily from it.

    Dimensions count the snapshot axis (with start, end and frequency when it
    holds timestamps), the investment periods and the scenarios. Component
    counts skip the `*Type` registries. Facets list the carriers buses use and
    the countries they sit in, `None` when neither is present.
    """
    with record_sql(record_dir) as sql:
        axis = sql.query(
            f'SELECT snapshot FROM "{sql.snapshot_axis}"'  # noqa: S608
        )
        snapshots = axis["snapshot"].drop_duplicates()
        timesteps = (
            pd.DatetimeIndex(snapshots)
            if sql.snapshot_is_timestamp
            else pd.Index(snapshots)
        )
        meta = sql.meta
        counts = {
            component: int(
                sql.query(
                    f'SELECT count(DISTINCT name) AS n FROM "{sql.static(component)}"'  # noqa: S608
                )["n"][0]
            )
            for component in sorted(sql.components)
            if not component.endswith("Type")
        }
        meta_view = sql.network_metadata
        meta_rows = sql.query(
            f'SELECT key, CAST(value AS VARCHAR) AS value FROM "{meta_view}"'  # noqa: S608
        )
        user_meta = {
            row.key: json.loads(row.value)
            for row in meta_rows.itertuples()
            if row.key is not None
        }
        facets: dict[str, Any] = {}
        if carriers := _carrier_facets(sql):
            facets["carriers"] = carriers
        if countries := _countries(sql):
            facets["countries"] = countries
        return {
            "dimensions": {
                "timesteps": _axis_info(timesteps),
                "periods": {"count": len(meta.periods)},
                "scenarios": {"count": len(meta.scenarios)},
            },
            "components_count": counts,
            "meta": sanitize_metadata(user_meta),
            "facets": facets or None,
        }
