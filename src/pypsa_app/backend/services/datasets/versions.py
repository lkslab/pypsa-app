"""The pinned fork's dataset table and defaults, read once per pin.

`data/versions.csv` lists every dataset version pypsa-eur knows (dataset,
version, source, space-separated tags, url); the default config's `data:`
block picks one per dataset by source and version, `latest` meaning the row
tagged `latest`, always among the rows tagged `supported` (the rule of
`dataset_version` in the fork's `rules/common.smk`). Both files are fetched
from GitHub raw at the workflow profile's `pinned_ref` and kept under the
store's `versions/<pin>/`: a pin is a commit, so the copy never goes stale,
and an offline hub keeps reading it.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import httpx
import yaml

from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.registry import DATASETS, DatasetSpec
from pypsa_app.backend.services.datasets.store import store_root
from pypsa_app.backend.workflows.profile import WorkflowProfile, get_profile

__all__ = [
    "CONFIG_FILE",
    "LAND_RULE_TECHS",
    "NOTED_SETTINGS",
    "PROFILE_ID",
    "VERSIONS_FILE",
    "LandRule",
    "PinnedDefaults",
    "VersionRow",
    "archive_url",
    "parse_defaults",
    "parse_versions",
    "pinned_copy",
    "pinned_defaults",
    "resolve_version",
    "select_version",
]

logger = logging.getLogger(__name__)

PROFILE_ID: Final = "pypsa-eur"
VERSIONS_FILE: Final = "data/versions.csv"
CONFIG_FILE: Final = "config/config.default.yaml"
_TIMEOUT: Final = 10.0
_PIN = re.compile(r"^[0-9a-f]{7,40}$")


@dataclass(frozen=True)
class VersionRow:
    """One row of the fork's `data/versions.csv`."""

    dataset: str
    version: str
    source: str
    url: str
    tags: frozenset[str]

    @property
    def supported(self) -> bool:
        return "supported" in self.tags

    @property
    def latest(self) -> bool:
        return "latest" in self.tags


# The technologies whose land the fork rules by CORINE class.
LAND_RULE_TECHS: Final = ("onwind", "solar", "solar-hsat")
# The config values input plots quote in their notes.
NOTED_SETTINGS: Final = (
    "sector.district_heating.dh_areas.buffer",
    "sector.district_heating.dh_areas.handle_missing_countries",
    "sector.district_heating.geothermal_geology.min_temperature",
    "sector.district_heating.geothermal_geology.hydrothermal_max_depth",
    "sector.district_heating.geothermal_geology.depths",
    "sector.enhanced_geothermal.min_temperature",
    "co2_budget.emissions_scope",
    "energy.energy_totals_year",
    "energy.base_emissions_year",
)


@dataclass(frozen=True)
class LandRule:
    """A technology's CORINE rule (`renewable.<tech>.corine`): the classes it
    may use, every other one excluded, and the distance it keeps from
    `distance_codes` (0 for none)."""

    allowed: frozenset[int]
    distance: float = 0.0
    distance_codes: frozenset[int] = frozenset()
    excluder_res: float = 100.0
    """The metres per cell the fork's excluder draws the rule at."""


def _land_rule(value: Any, excluder_res: Any) -> LandRule | None:
    """The fork's two forms: a list of grid codes, or a dict with
    `grid_codes` and optionally `distance` and `distance_grid_codes`."""
    if isinstance(value, list):
        value = {"grid_codes": value}
    if not isinstance(value, dict) or not value.get("grid_codes"):
        return None
    distance = float(value.get("distance") or 0.0)
    return LandRule(
        allowed=frozenset(int(c) for c in value["grid_codes"]),
        distance=distance,
        distance_codes=(
            frozenset(int(c) for c in value.get("distance_grid_codes") or ())
            if distance > 0
            else frozenset()
        ),
        excluder_res=float(excluder_res or 100.0),
    )


@dataclass(frozen=True)
class PinnedDefaults:
    """What the pinned fork decides for the datasets the store keeps."""

    pin: str
    versions: Mapping[str, VersionRow]
    """The selected row per kept, non-synthetic dataset and per dataset a
    synthetic one is derived from; a dataset whose configured source and
    version match no row is absent."""
    countries: tuple[str, ...]
    """The default config's country list."""
    default_cutout: str
    powerplants_filter: str | None = None
    """The default config's `electricity.powerplants_filter`: the pandas
    query build_powerplants keeps the plant list's units by (in service
    in the base year)."""
    distribution_key: Mapping[str, float] | None = None
    """The default config's `load.distribution_key`: the weights of GDP and
    population each country's electricity demand is split onto its regions
    by."""
    land_rules: Mapping[str, LandRule] | None = None
    """Each onshore technology's CORINE rule, by technology."""
    settings: Mapping[str, Any] = field(default_factory=dict)
    """The default config's values of `NOTED_SETTINGS` an input plot's notes
    quote, by dotted path; a path the config lacks is absent."""


def parse_versions(text: str) -> list[VersionRow]:
    """The rows of a versions table, the last of duplicate (dataset, version,
    source) keys winning, as the fork's loader does."""
    rows: dict[tuple[str, str, str], VersionRow] = {}
    for raw in csv.DictReader(io.StringIO(text)):
        dataset = (raw.get("dataset") or "").strip()
        version = (raw.get("version") or "").strip()
        source = (raw.get("source") or "").strip()
        if not dataset or not version or not source:
            continue
        rows[(dataset, version, source)] = VersionRow(
            dataset=dataset,
            version=version,
            source=source,
            url=(raw.get("url") or "").strip(),
            tags=frozenset((raw.get("tags") or "").split()),
        )
    return list(rows.values())


def select_version(
    rows: list[VersionRow], name: str, *, source: str, version: str
) -> VersionRow | None:
    """The row `dataset_version` picks for `name`, or None."""
    for row in rows:
        if row.dataset != name or row.source != source or not row.supported:
            continue
        if version == "latest" and row.latest:
            return row
        if version != "latest" and row.version == version:
            return row
    return None


def parse_defaults(pin: str, versions_text: str, config_text: str) -> PinnedDefaults:
    """The defaults the two pinned files decide, for the kept datasets."""
    rows = parse_versions(versions_text)
    try:
        config: Any = yaml.safe_load(config_text) or {}
    except yaml.YAMLError as exc:
        msg = f"the pinned fork's {CONFIG_FILE} does not parse: {exc}"
        raise DatasetError(msg) from exc
    data = config.get("data") or {}
    selected: dict[str, VersionRow] = {}
    names = [spec.name for spec in DATASETS.values() if not spec.synthetic]
    names += [name for spec in DATASETS.values() for name in spec.derived_from]
    for name in names:
        chosen = data.get(name) or {}
        row = select_version(
            rows,
            name,
            source=str(chosen.get("source", "archive")),
            version=str(chosen.get("version", "latest")),
        )
        if row is not None:
            selected[name] = row
    countries = tuple(str(c) for c in config.get("countries") or ())
    cutout = str((config.get("atlite") or {}).get("default_cutout") or "")
    plant_filter = (config.get("electricity") or {}).get("powerplants_filter")
    key = (config.get("load") or {}).get("distribution_key")
    renewable = config.get("renewable") or {}
    land_rules = {
        tech: rule
        for tech in LAND_RULE_TECHS
        if (
            rule := _land_rule(
                (renewable.get(tech) or {}).get("corine"),
                (renewable.get(tech) or {}).get("excluder_resolution"),
            )
        )
    }
    settings = {
        path: value
        for path in NOTED_SETTINGS
        if (value := _dotted(config, path)) is not None
    }
    return PinnedDefaults(
        pin=pin,
        versions=selected,
        countries=countries,
        default_cutout=cutout,
        powerplants_filter=plant_filter if isinstance(plant_filter, str) else None,
        distribution_key=(
            {str(k): float(v) for k, v in key.items()}
            if isinstance(key, dict)
            else None
        ),
        land_rules=land_rules,
        settings=settings,
    )


def _dotted(config: Any, path: str) -> Any:
    """The config value at the dotted `path`, or None."""
    value = config
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def archive_url(row: VersionRow, file_name: str, archive_files: tuple[str, ...]) -> str:
    """Where the archive serves `file_name` of `row`'s version: a row's url is
    either one of the version's files or the folder holding them."""
    base = row.url.rstrip("/")
    last = base.rsplit("/", 1)[-1]
    if last in archive_files:
        base = base.rsplit("/", 1)[0]
    return f"{base}/{file_name}"


def resolve_version(
    spec: DatasetSpec, version: str | None, defaults: PinnedDefaults
) -> str:
    """The version to fetch: the one asked for, else the pinned default (for
    a synthetic dataset the versions it is derived from, or the default
    cutout)."""
    if version:
        return version
    if spec.derived_from:
        parts = []
        for name in spec.derived_from:
            row = defaults.versions.get(name)
            if row is None:
                msg = f"the pinned workflow names no version of {name}"
                raise DatasetError(msg)
            parts.append(f"{name}-{row.version}")
        return "_".join(parts)
    if spec.synthetic:
        if not defaults.default_cutout:
            msg = "the pinned workflow names no default cutout"
            raise DatasetError(msg)
        return defaults.default_cutout
    row = defaults.versions.get(spec.name)
    if row is None:
        msg = f"the pinned workflow names no version of {spec.title}"
        raise DatasetError(msg)
    return row.version


Fetch = Callable[[str], str]


def _fetch_raw(url: str) -> str:
    response = httpx.get(url, timeout=_TIMEOUT, follow_redirects=True)
    response.raise_for_status()
    return response.text


# The fetcher tests swap for one that never reaches the network.
_fetcher: Fetch = _fetch_raw


def set_fetcher(fetch: Fetch) -> Fetch:
    """Install `fetch` for the pinned files and return the previous one."""
    global _fetcher  # noqa: PLW0603 - one process-wide seam, swapped by tests
    previous = _fetcher
    _fetcher = fetch
    return previous


def _raw_url(profile: WorkflowProfile, pin: str, path: str) -> str:
    owner, repo = profile.repo_url.rstrip("/").removesuffix(".git").split("/")[-2:]
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{pin}/{path}"


def pinned_copy(pin: str, path: str = CONFIG_FILE) -> Path:
    """Where the store keeps its copy of the pinned fork's `path`."""
    return store_root() / "versions" / pin / Path(path).name


def _pinned_file(profile: WorkflowProfile, pin: str, path: str) -> str:
    cached = pinned_copy(pin, path)
    if cached.is_file():
        return cached.read_text()
    url = _raw_url(profile, pin, path)
    try:
        text = _fetcher(url)
    except httpx.HTTPError as exc:
        msg = f"the pinned fork's {path} could not be read from {url}: {exc}"
        raise DatasetError(msg) from exc
    cached.parent.mkdir(parents=True, exist_ok=True)
    part = cached.with_name(f".{cached.name}.part")
    part.write_text(text)
    part.replace(cached)
    return text


_memo: dict[str, PinnedDefaults] = {}
_memo_lock = threading.Lock()


def pinned_defaults(pin: str | None = None) -> PinnedDefaults:
    """The pinned fork's defaults for the kept datasets, `pin` defaulting to
    the pypsa-eur profile's `pinned_ref`. Raises `DatasetError` when neither
    the store's copy nor GitHub raw has the files."""
    profile = get_profile(PROFILE_ID)
    if profile is None:  # pragma: no cover - the profile ships with the app
        msg = f"no {PROFILE_ID} workflow profile"
        raise DatasetError(msg)
    ref = pin or profile.pinned_ref
    if not _PIN.match(ref):
        msg = f"the pin {ref!r} is not a commit"
        raise DatasetError(msg)
    key = f"{store_root()}:{ref}"
    with _memo_lock:
        if key in _memo:
            return _memo[key]
    defaults = parse_defaults(
        ref,
        _pinned_file(profile, ref, VERSIONS_FILE),
        _pinned_file(profile, ref, CONFIG_FILE),
    )
    with _memo_lock:
        _memo[key] = defaults
    return defaults


def clear_memo() -> None:
    """Forget the parsed defaults (tests, and a store wiped under a process)."""
    with _memo_lock:
        _memo.clear()
