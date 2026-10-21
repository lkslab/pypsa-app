"""Which run files each input layer reads, resolved inside the project workdir.

pypsa-eur writes a run's derived inputs to `resources/<run>/` and keeps the
raw downloads under `data/<name>/<source>/<version>/`. A remote backend brings
only part of that back (`pypsa-app.yaml`'s pull list), so a file can be
missing here while the cluster has it; the error says so.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.kernel.workdir import is_plain_relative
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ResourceLayer

__all__ = ["LayerFiles", "layer_files"]

_SALT_CAVERNS = "data/h2_salt_caverns/*/*/h2_salt_caverns_GWh_per_sqkm.geojson"
_LAYER_FILES: dict[str, str] = {
    "co2_storage": "co2_sequestration_potentials.geojson",
}


@dataclass(frozen=True)
class LayerFiles:
    """The layer's own file and the run's shapes it is framed on."""

    data: Path
    country_shapes: Path
    europe_shape: Path
    onshore_regions: Path
    offshore_regions: Path

    def all(self) -> list[Path]:
        return [
            self.data,
            self.country_shapes,
            self.europe_shape,
            self.onshore_regions,
            self.offshore_regions,
        ]


def _resources(workdir: Path, run: str) -> Path:
    if run and not is_plain_relative(run):
        msg = f"run {run!r} is not a plain run name"
        raise ChartRenderError(msg)
    return workdir / "resources" / PurePosixPath(run) if run else workdir / "resources"


def _existing(path: Path, workdir: Path) -> Path:
    if not path.is_file():
        rel = path.relative_to(workdir) if path.is_relative_to(workdir) else path
        msg = (
            f"the run's file {rel.as_posix()} is not on this machine; a run on a "
            "remote backend keeps its data/ and resources/ on the cluster"
        )
        raise ChartRenderError(msg)
    return path


def layer_files(workdir: Path, run: str, layer: ResourceLayer) -> LayerFiles:
    """The files `layer` needs for `run`, each checked to exist."""
    resources = _resources(workdir, run)
    if layer == "salt_caverns":
        found = sorted(workdir.glob(_SALT_CAVERNS))
        data = (
            found[-1] if found else workdir / _SALT_CAVERNS.replace("*/*", "<version>")
        )
    else:
        data = resources / _LAYER_FILES[layer]
    return LayerFiles(
        data=_existing(data, workdir),
        country_shapes=_existing(resources / "country_shapes.geojson", workdir),
        europe_shape=_existing(resources / "europe_shape.geojson", workdir),
        onshore_regions=_existing(resources / "onshore_regions.geojson", workdir),
        offshore_regions=_existing(resources / "offshore_regions.geojson", workdir),
    )
