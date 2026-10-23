"""The store's layout: one folder per dataset version and its manifest.

`<data dir>/cache/datasets/<dataset>/<version>/` holds the version's files and
`manifest.json` (where they came from, when, and each file's size and
sha256). A version counts as present only when its manifest lists every file
the registry names and each is on disk at the recorded size, so a fetch that
died halfway reads as missing, never as present.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, ValidationError

from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.registry import DatasetSpec, dataset_spec
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "MANIFEST",
    "DatasetState",
    "Manifest",
    "ManifestFile",
    "dataset_dir",
    "dataset_state",
    "present_files",
    "read_manifest",
    "store_root",
    "write_manifest",
]

MANIFEST: Final = "manifest.json"
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ManifestFile(BaseModel):
    name: str
    size: int
    sha256: str


class Manifest(BaseModel):
    """What one dataset version's folder holds and where it came from."""

    dataset: str
    version: str
    source: str
    """`archive`, or the backend name for a synthetic dataset."""
    url: str
    origin: str
    """`archive` or `backend:<name>`: the route the files took."""
    fetched_at: datetime
    files: list[ManifestFile]


def store_root() -> Path:
    """The store's root under the data dir (not created here)."""
    return settings.data_dir_path / "cache" / "datasets"


def _segment(value: str, what: str) -> str:
    if not _SEGMENT.match(value) or value in {".", ".."}:
        msg = f"{what} {value!r} is not a plain name"
        raise DatasetError(msg)
    return value


def dataset_dir(name: str, version: str) -> Path:
    """The folder of `name` at `version` (not created here)."""
    return store_root() / _segment(name, "dataset") / _segment(version, "version")


def read_manifest(name: str, version: str) -> Manifest | None:
    """The manifest of `name` at `version`, None when absent or unreadable."""
    path = dataset_dir(name, version) / MANIFEST
    try:
        return Manifest.model_validate_json(path.read_text())
    except (OSError, ValidationError):
        return None


def write_manifest(manifest: Manifest) -> Path:
    """Write `manifest` into its version's folder, atomically."""
    folder = dataset_dir(manifest.dataset, manifest.version)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / MANIFEST
    part = folder / f".{MANIFEST}.part"
    part.write_text(json.dumps(manifest.model_dump(mode="json"), indent=2))
    part.replace(path)
    return path


def now() -> datetime:
    return datetime.now(UTC)


def present_files(spec: DatasetSpec, version: str) -> dict[str, Path] | None:
    """Every file the registry names for `spec` at `version`, by name, when
    the version is complete on disk; None otherwise."""
    manifest = read_manifest(spec.name, version)
    if manifest is None:
        return None
    sizes = {f.name: f.size for f in manifest.files}
    folder = dataset_dir(spec.name, version)
    found: dict[str, Path] = {}
    for name in spec.files:
        path = folder / name
        try:
            size = path.stat().st_size
        except OSError:
            return None
        if sizes.get(name) != size:
            return None
        found[name] = path
    return found


@dataclass(frozen=True)
class DatasetState:
    """Whether one dataset version is in the store."""

    name: str
    title: str
    version: str | None
    present: bool
    files: dict[str, Path]
    size: int
    fetching: bool = False
    reason: str | None = None


def dataset_state(
    name: str, version: str | None, *, fetching: bool = False
) -> DatasetState:
    """The store's state of `name` at `version`; a None version (the fork
    names none the app can read) is never present."""
    spec = dataset_spec(name)
    if spec is None:
        msg = f"the store keeps no dataset {name!r}"
        raise DatasetError(msg)
    if version is None:
        return DatasetState(
            name=name,
            title=spec.title,
            version=None,
            present=False,
            files={},
            size=0,
            fetching=fetching,
            reason=f"the pinned workflow names no version of {spec.title}",
        )
    files = present_files(spec, version)
    if files is None:
        return DatasetState(
            name=name,
            title=spec.title,
            version=version,
            present=False,
            files={},
            size=0,
            fetching=fetching,
            reason=(
                f"{spec.title} ({version}) is being fetched"
                if fetching
                else f"{spec.title} ({version}) is not fetched yet"
            ),
        )
    return DatasetState(
        name=name,
        title=spec.title,
        version=version,
        present=True,
        files=files,
        size=sum(p.stat().st_size for p in files.values()),
        fetching=False,
    )
