"""A network record's headline facts: axes, component counts, `n.meta` and facets."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, TypedDict

import pandas as pd

from pypsa_app.backend.utils.serializers import is_nonfinite_float, sanitize_metadata
from recordstats import open_record

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats import RecordReader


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


def _carrier_facets(reader: RecordReader) -> dict[str, dict[str, Any]]:
    """Each carrier a bus uses, with the finite attributes its Carrier row sets."""
    used = reader.carriers()
    attributes: dict[str, dict[str, Any]] = {}
    if used and "Carrier" in reader.components:
        frame = reader.static("Carrier").drop_duplicates("name")
        columns = [c for c in frame.columns if c != "name"]
        for row in frame.to_dict("records"):
            attributes[row["name"]] = {
                col: _plain(row[col])
                for col in columns
                if row[col] is not None and not is_nonfinite_float(row[col])
            }
    return {carrier: attributes.get(carrier, {}) for carrier in used}


def _countries(reader: RecordReader) -> list[str]:
    if "Bus" not in reader.components or "country" not in reader.static_columns("Bus"):
        return []
    frame = reader.static("Bus", ["country"]).dropna(subset=["country"])
    return sorted({str(c) for c in frame["country"]})


def record_info(record_dir: Path) -> RecordInfo:
    """The headline facts of the record at `record_dir`, read lazily from it.

    Dimensions count the snapshot axis (with start, end and frequency when it
    holds timestamps), the investment periods and the scenarios. Component
    counts skip the `*Type` registries. Facets list the carriers buses use and
    the countries they sit in, `None` when neither is present.
    """
    with open_record(record_dir) as reader:
        timesteps = reader.snapshots()
        meta = reader.meta
        counts = {
            component: len(reader.members(component))
            for component in sorted(reader.components)
            if not component.endswith("Type")
        }
        user_meta = reader.metadata()
        facets: dict[str, Any] = {}
        if carriers := _carrier_facets(reader):
            facets["carriers"] = carriers
        if countries := _countries(reader):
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
