"""Which run files each input layer reads, resolved inside the project workdir.

pypsa-eur writes a run's derived inputs to `resources/<run>/`, or to
`resources/` itself for the files shared between the runs of one submission
(`run.shared_resources.policy: base`), and keeps the raw downloads under
`data/<name>/<source>/<version>/`. A remote backend brings only part of that
back (`pypsa-app.yaml`'s pull list), so a file can be missing here while the
cluster has it; the error says so. Some files are optional: a map draws less
without them and says so in a note.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.kernel.workdir import is_plain_relative
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.registry import dataset_spec
from pypsa_app.backend.services.datasets.store import dataset_state
from pypsa_app.backend.services.datasets.versions import (
    pinned_copy,
    pinned_defaults,
    resolve_version,
)

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ResourceLayer, ResourceTech
    from pypsa_app.backend.services.datasets.versions import LandRule, PinnedDefaults

__all__ = [
    "STORE_LAYERS",
    "LayerFiles",
    "StoreFiles",
    "dataset_files",
    "layer_files",
    "store_files",
    "store_tech",
    "techs_of",
]

_SALT_CAVERNS = "data/h2_salt_caverns/*/*/h2_salt_caverns_GWh_per_sqkm.geojson"
_OFFWIND: tuple[str, ...] = ("offwind-ac", "offwind-dc", "offwind-float")
# The layer's main file; `{tech}` is the first technology it shows.
_DATA: dict[str, str] = {
    "co2_storage": "co2_sequestration_potentials.geojson",
    "capacity_factor": "capacity_factor_{tech}.nc",
    "land_availability": "availability_matrix_{tech}.nc",
    "power_plants": "powerplants.csv",
    "grid": "networks/base.nc",
    "plants_on_grid": "networks/base.nc",
}
_AVAILABILITY = "availability_matrix_{tech}.nc"
_ELIGIBILITY = "availability_grid_{tech}.nc"
_PROFILE = "profile_{tech}.nc"
_BUSMAPS = {
    "busmap_simplify": "busmap_simplify_network.csv",
    "busmap_cluster": "busmap_cluster_network.csv",
}


@dataclass(frozen=True)
class LayerFiles:
    """The layer's own file, the run's shapes it is framed on, and what else
    it reads by role: `availability:<tech>` (the 0.3° matrix), `eligibility:
    <tech>` (the excluder-resolution grid), `profile:<tech>` (the per-region
    profile of a further offshore kind), `busmap_simplify`, `busmap_cluster`,
    `plants`. Optional roles are present only when the file
    is."""

    data: Path
    country_shapes: Path
    europe_shape: Path
    onshore_regions: Path
    offshore_regions: Path
    extra: dict[str, Path] = field(default_factory=dict)

    def all(self) -> list[Path]:
        return [
            self.data,
            self.country_shapes,
            self.europe_shape,
            self.onshore_regions,
            self.offshore_regions,
            *self.extra.values(),
        ]


def techs_of(tech: ResourceTech | str) -> tuple[str, ...]:
    """The pypsa-eur technologies one query technology stands for."""
    return _OFFWIND if tech == "offwind" else (str(tech),)


def _resources(workdir: Path, run: str) -> list[Path]:
    """Where a run's file may lie: its own folder, then the shared one."""
    if run and not is_plain_relative(run):
        msg = f"run {run!r} is not a plain run name"
        raise ChartRenderError(msg)
    shared = workdir / "resources"
    return [shared / PurePosixPath(run), shared] if run else [shared]


def _find(folders: list[Path], name: str) -> Path | None:
    for folder in folders:
        if (folder / name).is_file():
            return folder / name
    return None


def _required(folders: list[Path], name: str, workdir: Path) -> Path:
    found = _find(folders, name)
    if found is not None:
        return found
    path = folders[0] / name
    rel = path.relative_to(workdir) if path.is_relative_to(workdir) else path
    msg = (
        f"the run's file {rel.as_posix()} is not on this machine; a run on a "
        "remote backend keeps its data/ and resources/ on the cluster"
    )
    raise ChartRenderError(msg)


def _optional(folders: list[Path], names: dict[str, str]) -> dict[str, Path]:
    found = {role: _find(folders, name) for role, name in names.items()}
    return {role: path for role, path in found.items() if path is not None}


def layer_files(
    workdir: Path,
    run: str,
    layer: ResourceLayer,
    tech: ResourceTech | str = "onwind",
    *,
    by: str = "cell",
) -> LayerFiles:
    """The files `layer` needs for `run`, the required ones checked to exist;
    `by="region"` reads the capacity factor from the per-region profiles."""
    folders = _resources(workdir, run)
    techs = techs_of(tech)
    extra: dict[str, Path] = {}
    if layer == "potential" or (layer == "capacity_factor" and by == "region"):
        data = _required(folders, _PROFILE.format(tech=techs[0]), workdir)
        extra.update(
            _optional(
                folders, {f"profile:{t}": _PROFILE.format(tech=t) for t in techs[1:]}
            )
        )
    elif layer == "salt_caverns":
        found = sorted(workdir.glob(_SALT_CAVERNS))
        data = (
            found[-1] if found else workdir / _SALT_CAVERNS.replace("*/*", "<version>")
        )
        if not data.is_file():
            data = _required([data.parent], data.name, workdir)
    else:
        data = _required(folders, _DATA[layer].format(tech=techs[0]), workdir)
    if layer == "capacity_factor" and by == "cell":
        extra[f"availability:{techs[0]}"] = _required(
            folders, _AVAILABILITY.format(tech=techs[0]), workdir
        )
    if (layer == "capacity_factor" and by == "cell") or layer == "land_availability":
        extra.update(
            _optional(
                folders,
                {f"availability:{t}": _AVAILABILITY.format(tech=t) for t in techs[1:]},
            )
        )
    if layer == "land_availability":
        extra.update(
            _optional(
                folders,
                {f"eligibility:{t}": _ELIGIBILITY.format(tech=t) for t in techs},
            )
        )
    if layer in ("grid", "plants_on_grid"):
        extra.update(_optional(folders, _BUSMAPS))
    if layer == "plants_on_grid":
        extra["plants"] = _required(folders, _DATA["power_plants"], workdir)
    return LayerFiles(
        data=data,
        country_shapes=_required(folders, "country_shapes.geojson", workdir),
        europe_shape=_required(folders, "europe_shape.geojson", workdir),
        onshore_regions=_required(folders, "onshore_regions.geojson", workdir),
        offshore_regions=_required(folders, "offshore_regions.geojson", workdir),
        extra=extra,
    )


# The layers drawn from the app's dataset store, not a run's files, and the
# dataset each reads.
STORE_LAYERS: dict[str, str] = {
    "built_up": "corine",
    "cell_capacity_factor": "cell_capacity_factor",
    "existing_plants": "powerplants",
    "existing_grid": "osm",
    "population": "nuts3_population",
    "land_cover": "corine",
    "industry_sites": "industrial_sites",
    "dh_areas": "dh_areas_map",
    "geothermal_temperature": "geothermal_temperature",
    # the store tables the input charts read (no map layer)
    "emission_history": "emission_history",
    "energy_balance": "energy_balance_summary",
    "industry_heat": "industry_heat_demand",
}
# The pinned config's values each store layer's notes quote.
_SETTINGS: dict[str, tuple[str, ...]] = {
    "dh_areas": (
        "sector.district_heating.dh_areas.buffer",
        "sector.district_heating.dh_areas.handle_missing_countries",
    ),
    "geothermal_temperature": (
        "sector.district_heating.geothermal_geology.min_temperature",
        "sector.district_heating.geothermal_geology.hydrothermal_max_depth",
        "sector.district_heating.geothermal_geology.depths",
        "sector.enhanced_geothermal.min_temperature",
    ),
    "emission_history": ("co2_budget.emissions_scope", "energy.base_emissions_year"),
    "energy_balance": ("energy.energy_totals_year",),
    "industry_heat": ("industry.reference_year", "sector.industry_t.endogen"),
}
# The one file each table layer reads, and the others by role.
_TABLES: dict[str, tuple[str, dict[str, str]]] = {
    "dh_areas": ("dh_areas.geojson", {"shares": "district_heat_share.csv"}),
    "geothermal_temperature": ("geothermal_temperature.nc", {}),
    "emission_history": ("emission_history.csv", {}),
    "energy_balance": ("energy_balance_summary.csv", {}),
    "industry_heat": ("industry_heat_demand.csv", {}),
}
_CORINE = "corine.tif"
_NUTS3 = "nuts3_population.geojson"
_SITES = "industrial_sites.csv"
_SITES_LEFT_OUT = "industrial_sites_left_out.csv"
_GRID = {"lines": "lines.csv", "links": "links.csv", "buses": "buses.csv"}


@dataclass(frozen=True)
class StoreFiles:
    """A store-backed layer's files: the main one and the rest by role, from
    one dataset version."""

    dataset: str
    version: str
    data: Path
    extra: dict[str, Path] = field(default_factory=dict)
    query: str | None = None
    """The pinned workflow's filter on the rows (the plant list's units in
    service); its config copy is among `extra`, so the cache key follows it."""
    land_rule: LandRule | None = None
    """The technology's CORINE rule from the pinned config (the land cover
    map), its config copy among `extra` as for `query`."""
    distribution_key: dict[str, float] | None = None
    """The pinned workflow's `load.distribution_key` (the population map's
    note), its config copy among `extra` as for `query`."""
    settings: dict[str, Any] = field(default_factory=dict)
    """The pinned config's values the layer's notes quote, by dotted path,
    its config copy among `extra` as for `query`."""

    def all(self) -> list[Path]:
        return [self.data, *self.extra.values()]


def store_tech(tech: str) -> str:
    """The technology whose cell file a store layer reads: the offshore kinds
    collapse to bottom-fixed offwind-ac (offwind-dc shares its turbine and
    correction; floating has its own query value)."""
    return "offwind-ac" if tech in ("offwind", "offwind-dc") else tech


def _stored(
    dataset: str, cutout: str | None
) -> tuple[PinnedDefaults, str, dict[str, Path]]:
    """The pinned defaults, the version of `dataset` they ask for and its
    files in the store, or a refusal naming what is missing."""
    spec = dataset_spec(dataset)
    if spec is None:  # pragma: no cover - callers name kept datasets
        msg = f"the store keeps no dataset {dataset}"
        raise ChartRenderError(msg)
    try:
        defaults = pinned_defaults()
        version = resolve_version(spec, cutout, defaults)
    except DatasetError as exc:
        raise ChartRenderError(exc.detail) from exc
    state = dataset_state(dataset, version)
    if not state.present:
        msg = (
            f"{spec.title} ({version}) is not in the app's dataset store yet; it "
            "is fetched on first use, or run `scripts/sync_datasets.py --fetch`"
        )
        raise ChartRenderError(msg)
    return defaults, version, state.files


def dataset_files(dataset: str) -> StoreFiles:
    """Every file of a store dataset no layer draws (the technology-data cost
    tables a network chart reads), at the pinned version; `data` is the first,
    the rest are `extra` by file name."""
    _, version, files = _stored(dataset, None)
    first, *rest = sorted(files)
    return StoreFiles(dataset, version, files[first], {n: files[n] for n in rest})


def store_files(  # noqa: PLR0911 - one branch and return per layer
    layer: str, tech: str, cutout: str | None
) -> StoreFiles:
    """The files of a store-backed `layer` at the version the pinned workflow
    asks for (the `cutout` for the capacity factor per cell)."""
    dataset = STORE_LAYERS[layer]
    defaults, version, files = _stored(dataset, cutout)
    if layer == "built_up":
        return StoreFiles(dataset, version, files[_CORINE])
    if layer == "land_cover":
        rule = (defaults.land_rules or {}).get(store_tech(tech))
        if rule is None:
            msg = (
                f"{tech} has no land-cover rule in the workflow; the land cover "
                "map shows onwind, solar and solar-hsat"
            )
            raise ChartRenderError(msg)
        config = pinned_copy(defaults.pin)
        return StoreFiles(
            dataset,
            version,
            files[_CORINE],
            {"config": config} if config.is_file() else {},
            land_rule=rule,
        )
    if layer == "population":
        # the config copy carries the distribution key the notes name
        config = pinned_copy(defaults.pin)
        return StoreFiles(
            dataset,
            version,
            files[_NUTS3],
            {"config": config} if config.is_file() else {},
            distribution_key=(
                dict(defaults.distribution_key) if defaults.distribution_key else None
            ),
        )
    if layer == "existing_plants":
        config = pinned_copy(defaults.pin)
        return StoreFiles(
            dataset,
            version,
            files["powerplants.csv"],
            {"config": config} if config.is_file() else {},
            query=defaults.powerplants_filter,
        )
    if layer in _TABLES:
        main, others = _TABLES[layer]
        config = pinned_copy(defaults.pin)
        extra = {role: files[name] for role, name in others.items()}
        if config.is_file():
            extra["config"] = config
        return StoreFiles(
            dataset,
            version,
            files[main],
            extra,
            settings={
                path: defaults.settings[path]
                for path in _SETTINGS[layer]
                if path in defaults.settings
            },
        )
    if layer == "industry_sites":
        return StoreFiles(
            dataset,
            version,
            files[_SITES],
            {"left_out": files[_SITES_LEFT_OUT]},
        )
    if layer == "existing_grid":
        return StoreFiles(
            dataset,
            version,
            files[_GRID["lines"]],
            {"links": files[_GRID["links"]], "buses": files[_GRID["buses"]]},
        )
    name = f"capacity_factor_{store_tech(tech)}.nc"
    if name not in files:
        msg = f"the store holds no capacity factor per cell for {tech}"
        raise ChartRenderError(msg)
    return StoreFiles(dataset, version, files[name])
