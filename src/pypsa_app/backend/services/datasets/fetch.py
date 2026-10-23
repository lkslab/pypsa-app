"""Fill the store with one dataset version.

Two routes, tried in order. A configured cluster backend may hold the version
in `<remote_root>/.datasets/<dataset>/<version>/`, where
`scripts/precompute_cell_cf.py` writes the synthetic datasets and where an
operator may stage raw ones; it is pulled with rsync over the backend's own
ssh transport, symlinks followed. Otherwise a raw dataset comes from the
data.pypsa.org archive the pinned fork's versions table names: https only,
every hop's host checked against private and reserved addresses, a byte cap
per file. Files land in a staging folder first and move into the version's
folder one by one, the manifest last, so a fetch that dies leaves a version
that reads as missing.
"""

from __future__ import annotations

import hashlib
import logging
import shlex
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from typing import IO, TYPE_CHECKING, Final, Protocol
from urllib.parse import urljoin, urlparse

import httpx

from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.registry import DatasetSpec, dataset_spec
from pypsa_app.backend.services.datasets.store import (
    Manifest,
    ManifestFile,
    dataset_dir,
    now,
    present_files,
    read_manifest,
    store_root,
    write_manifest,
)
from pypsa_app.backend.services.datasets.versions import (
    PinnedDefaults,
    archive_url,
    pinned_defaults,
)
from pypsa_app.backend.services.runs.backends_file import load_backends_file
from pypsa_app.backend.services.runs.compute.slurm_ssh import SlurmSshComputeBackend
from pypsa_app.backend.services.runs.compute.ssh import SSH_TRANSPORT_FAILURE_EXIT
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import validate_external_url

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = [
    "REMOTE_FOLDER",
    "Remote",
    "SlurmRemote",
    "configured_remotes",
    "fetch_dataset",
    "resolve_version",
]

logger = logging.getLogger(__name__)

REMOTE_FOLDER: Final = ".datasets"
_HTTP_TIMEOUT: Final = httpx.Timeout(connect=10, read=60, write=None, pool=5)
_MAX_REDIRECTS: Final = 3
_RSYNC_TIMEOUT: Final = 900.0
_CHUNK: Final = 1024 * 1024


class Remote(Protocol):
    """A place a dataset version may already sit, outside the hub."""

    name: str

    def has(self, dataset: str, version: str) -> bool: ...

    def pull(self, dataset: str, version: str, dest: Path) -> None: ...


@dataclass
class SlurmRemote:
    """A slurm-ssh backend's `.datasets/` folder."""

    name: str
    backend: SlurmSshComputeBackend

    def _folder(self, dataset: str, version: str) -> str:
        return f"{self.backend.remote_root}/{REMOTE_FOLDER}/{dataset}/{version}"

    def has(self, dataset: str, version: str) -> bool:
        folder = shlex.quote(self._folder(dataset, version))
        result = self.backend.session.run(f"test -d {folder}", check=False)
        if result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            msg = f"the backend {self.name} is unreachable: {result.stderr.strip()}"
            raise DatasetError(msg)
        return result.ok

    def pull(self, dataset: str, version: str, dest: Path) -> None:
        session = self.backend.session
        source = f"{session.target}:{self._folder(dataset, version)}/"
        session.rsync(
            ["-rL", "--chmod=F644", source, f"{dest}/"], timeout=_RSYNC_TIMEOUT
        )


def configured_remotes() -> list[Remote]:
    """Every configured slurm-ssh backend, in the backends file's order."""
    return [
        SlurmRemote(name=spec.name, backend=SlurmSshComputeBackend.from_spec(spec))
        for spec in load_backends_file(settings.backends_file_path)
    ]


def resolve_version(
    spec: DatasetSpec, version: str | None, defaults: PinnedDefaults
) -> str:
    """The version to fetch: the one asked for, else the pinned default (the
    default cutout for a synthetic dataset)."""
    if version:
        return version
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checked_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        msg = f"the archive url {url} is not https"
        raise DatasetError(msg)
    try:
        validate_external_url(url)
    except ValueError as exc:
        msg = f"the archive url {url} is refused: {exc}"
        raise DatasetError(msg) from exc
    return url


def _copy_capped(chunks: Iterator[bytes], dest: Path, cap: int, what: str) -> None:
    written = 0
    with dest.open("wb") as handle:
        for chunk in chunks:
            written += len(chunk)
            if written > cap:
                msg = f"{what} exceeds its cap of {cap // (1024 * 1024)} MB"
                raise DatasetError(msg)
            handle.write(chunk)


def _download(url: str, dest: Path, cap: int) -> None:
    """Stream `url` into `dest`, following at most three checked redirects."""
    current = _checked_url(url)
    for _ in range(_MAX_REDIRECTS + 1):
        with httpx.stream(
            "GET", current, follow_redirects=False, timeout=_HTTP_TIMEOUT
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location", "")
                current = _checked_url(urljoin(current, location))
                continue
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                msg = f"the archive answered {response.status_code} for {current}"
                raise DatasetError(msg) from exc
            length = response.headers.get("content-length")
            if length and int(length) > cap:
                msg = f"{current} is {int(length) // (1024 * 1024)} MB, over its cap"
                raise DatasetError(msg)
            _copy_capped(response.iter_bytes(_CHUNK), dest, cap, current)
            return
    msg = f"{url} redirects more than {_MAX_REDIRECTS} times"
    raise DatasetError(msg)


def _unpack(zip_path: Path, members: dict[str, str], staging: Path, cap: int) -> None:
    """Extract the named members of `zip_path` into `staging` under their new
    names; any other member is left in the archive."""
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        msg = f"{zip_path.name} is not a zip archive"
        raise DatasetError(msg) from exc
    with archive:
        for member, name in members.items():
            try:
                info = archive.getinfo(member)
            except KeyError as exc:
                msg = f"{zip_path.name} holds no {member}"
                raise DatasetError(msg) from exc
            if info.file_size > cap:
                msg = f"{member} in {zip_path.name} is over its cap"
                raise DatasetError(msg)
            with archive.open(info) as source:
                _copy_capped(_reader(source), staging / name, cap, member)
    zip_path.unlink()


def _reader(handle: IO[bytes]) -> Iterator[bytes]:
    return iter(lambda: handle.read(_CHUNK), b"")


def _from_archive(spec: DatasetSpec, defaults: PinnedDefaults, staging: Path) -> str:
    row = defaults.versions.get(spec.name)
    if row is None:
        msg = f"the pinned workflow names no archive version of {spec.title}"
        raise DatasetError(msg)
    for file_name in spec.archive_files:
        url = archive_url(row, file_name, spec.archive_files)
        target = staging / file_name
        _download(url, target, spec.byte_cap)
        if file_name in spec.unpack:
            _unpack(target, dict(spec.unpack[file_name]), staging, spec.byte_cap)
    return row.url


def _from_remote(
    spec: DatasetSpec, version: str, remotes: list[Remote], staging: Path
) -> Remote | None:
    for remote in remotes:
        try:
            if not remote.has(spec.name, version):
                continue
            remote.pull(spec.name, version, staging)
        except DatasetError:
            raise
        except Exception:
            logger.warning(
                "pulling %s %s from %s failed",
                spec.name,
                version,
                remote.name,
                exc_info=True,
            )
            continue
        if all((staging / name).is_file() for name in spec.files):
            return remote
        logger.warning("%s holds an incomplete %s %s", remote.name, spec.name, version)
    return None


def _publish(
    spec: DatasetSpec,
    version: str,
    staging: Path,
    *,
    source: str,
    url: str,
    origin: str,
) -> Manifest:
    folder = dataset_dir(spec.name, version)
    folder.mkdir(parents=True, exist_ok=True)
    entries: list[ManifestFile] = []
    for name in spec.files:
        staged = staging / name
        if not staged.is_file():
            msg = f"the fetch of {spec.title} ({version}) brought no {name}"
            raise DatasetError(msg)
        size = staged.stat().st_size
        if size > spec.byte_cap:
            msg = f"{name} of {spec.title} is over its cap"
            raise DatasetError(msg)
        entries.append(ManifestFile(name=name, size=size, sha256=_sha256(staged)))
        staged.replace(folder / name)
    manifest = Manifest(
        dataset=spec.name,
        version=version,
        source=source,
        url=url,
        origin=origin,
        fetched_at=now(),
        files=entries,
    )
    write_manifest(manifest)
    return manifest


def fetch_dataset(
    name: str,
    version: str | None = None,
    *,
    remotes: list[Remote] | None = None,
    defaults: PinnedDefaults | None = None,
) -> Manifest:
    """Make `name` at `version` (the pinned default when None) present in the
    store and return its manifest; a version already present is not fetched
    again. `remotes` defaults to the configured backends."""
    spec = dataset_spec(name)
    if spec is None:
        msg = f"the store keeps no dataset {name!r}"
        raise DatasetError(msg)
    pinned = defaults if defaults is not None else pinned_defaults()
    chosen = resolve_version(spec, version, pinned)
    if present_files(spec, chosen) is not None:
        existing = read_manifest(spec.name, chosen)
        if existing is not None:
            return existing
    staging = store_root() / ".staging" / f"{spec.name}-{chosen}-{uuid.uuid4().hex[:8]}"
    staging.mkdir(parents=True)
    try:
        found = _from_remote(
            spec,
            chosen,
            remotes if remotes is not None else configured_remotes(),
            staging,
        )
        if found is not None:
            return _publish(
                spec,
                chosen,
                staging,
                source="backend",
                url=f"{found.name}:{REMOTE_FOLDER}/{spec.name}/{chosen}",
                origin=f"backend:{found.name}",
            )
        if spec.synthetic:
            msg = (
                f"no configured backend holds {spec.title} ({chosen}); compute "
                "it on a cluster with scripts/precompute_cell_cf.py"
            )
            raise DatasetError(msg)
        url = _from_archive(spec, pinned, staging)
        return _publish(
            spec, chosen, staging, source="archive", url=url, origin="archive"
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
