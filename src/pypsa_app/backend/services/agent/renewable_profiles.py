"""Capacity factor ranges from the checkout's renewable profiles.

pypsa-eur's `build_renewable_profiles` writes `resources/<run>/profile_<tech>.nc`
per renewable: an hourly per-unit availability per bus (and resource bin)
with the installable capacity `p_nom_max` beside it. When a checkout holds
them (a run has built them), the assumptions chart shows each renewable's
mean capacity factor spread across the model's countries: the poorest and
the best country and the overall mean, capacity-weighted. A fresh checkout
holds none, and the chart shows nothing for it: a missing or unreadable
file is never a failure here.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.agent.assumptions_plan import TECH_MAP
from pypsa_app.backend.services.agent.figure_templates import CapacityFactor

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)

# The config's renewable carriers with a profile file, in pypsa-eur's names.
PROFILE_TECHNOLOGIES = (
    "onwind",
    "offwind-ac",
    "offwind-dc",
    "offwind-float",
    "solar",
    "solar-hsat",
)
_COUNTRY_CHARS = 2
_MIN_COUNTRIES = 2

# One bus's mean availability with its weight (installable capacity).
_Sample = tuple[str, float, float]


def profile_path(workdir: Path, cfg: dict[str, Any], technology: str) -> Path:
    """Where the checkout keeps one renewable's profile for the config's run."""
    name = (cfg.get("run") or {}).get("name") or ""
    if isinstance(name, list):
        name = name[0] if name else ""
    resources = workdir / "resources"
    if name:
        resources = resources / str(name)
    return resources / f"profile_{technology}.nc"


def _read_profile(path: Path) -> list[_Sample]:
    """Per bus, the capacity-weighted mean availability and its weight."""
    import xarray as xr  # noqa: PLC0415 heavy import, only when a profile exists

    try:
        with xr.open_dataset(path) as ds:
            mean = ds["profile"].mean("time")
            weight = ds["p_nom_max"].broadcast_like(mean)
            others = [d for d in mean.dims if d != "bus"]
            numerator = (mean * weight).sum(others)
            denominator = weight.sum(others)
            buses = [str(b) for b in mean["bus"].values]
            return [
                (bus, float(num), float(den))
                for bus, num, den in zip(
                    buses, numerator.values, denominator.values, strict=True
                )
                if den > 0
            ]
    except (OSError, KeyError, ValueError, TypeError):
        log.debug("Renewable profile not readable", extra={"path": str(path)})
        return []


def _summarise(samples: list[_Sample]) -> CapacityFactor | None:
    """The countries' weighted means, the lowest and highest named."""
    by_country: dict[str, list[float]] = {}
    for bus, numerator, denominator in samples:
        totals = by_country.setdefault(bus[:_COUNTRY_CHARS], [0.0, 0.0])
        totals[0] += numerator
        totals[1] += denominator
    means = {c: n / d for c, (n, d) in by_country.items() if d > 0}
    if len(means) < _MIN_COUNTRIES:
        return None
    low, high = min(means, key=means.__getitem__), max(means, key=means.__getitem__)
    total_n = sum(n for n, _d in by_country.values())
    total_d = sum(d for _n, d in by_country.values())
    return CapacityFactor(
        low_region=low,
        low=round(means[low], 3),
        high_region=high,
        high=round(means[high], 3),
        mean=round(total_n / total_d, 3),
    )


def capacity_factors(
    workdir: Path, cfg: dict[str, Any], technologies: list[str]
) -> dict[str, CapacityFactor]:
    """The capacity factor spread per charted renewable the checkout has
    profiles for; carriers priced by one row (offwind-ac and -dc) pool."""
    samples: dict[str, list[_Sample]] = {}
    for technology in PROFILE_TECHNOLOGIES:
        row = TECH_MAP.get(technology, (technology,))[0]
        if row not in technologies:
            continue
        path = profile_path(workdir, cfg, technology)
        if not path.is_file():
            continue
        samples.setdefault(row, []).extend(_read_profile(path))
    out: dict[str, CapacityFactor] = {}
    for row, rows in samples.items():
        summary = _summarise(rows)
        if summary is not None:
            out[row] = summary
    return out
