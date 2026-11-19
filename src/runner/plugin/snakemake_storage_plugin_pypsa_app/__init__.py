"""Standalone Snakemake storage plugin serving the output cache from a shared store.

This module is copied into a run's control directory and imported by Snakemake
itself, running under the workflow's pixi environment, so it must stay
importable on Python >= 3.12 with nothing beyond the standard library and the
Snakemake interface packages. Do not import `pypsa_app` or `runner` here.

Snakemake derives the plugin name from the module name, so this registers as
`pypsa-app` and claims `pypsa-app://`. Its flags are `--storage-pypsa-app-root`
and `--storage-pypsa-app-token`.

This phase has the local tier only. Under `root` the layout matches the
cluster dedup pass: blobs at `objects/<aa>/<sha256>` (0444), a pointer per key
at `index/<key><ext>` holding `<sha256> <size>\\n`, a pointer tree
`index/<key><ext>/<relpath>` for a directory output, scratch in `tmp/`. An
output is a symlink straight to the blob.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from snakemake_interface_storage_plugins.settings import StorageProviderSettingsBase
from snakemake_interface_storage_plugins.storage_object import (
    StorageObjectRead,
    StorageObjectWrite,
)
from snakemake_interface_storage_plugins.storage_provider import (
    ExampleQuery,
    Operation,
    QueryType,
    StorageProviderBase,
    StorageQueryValidationResult,
)

if TYPE_CHECKING:
    from snakemake_interface_storage_plugins.io import IOCacheStorageInterface

SCHEME = "pypsa-app"
TIMESTAMP_FILE = ".snakemake_timestamp"
OLD_CACHE_DIR = "output-cache"
_HEX = frozenset("0123456789abcdef")
_CHUNK = 1 << 20
_DIGEST_LEN = 64


@dataclass
class StorageProviderSettings(StorageProviderSettingsBase):
    """CLI settings for the `pypsa-app` storage plugin."""

    root: str | None = field(
        default=None,
        metadata={
            "help": "Root directory of the local tier, holding objects/ and index/.",
            "required": True,
            # See the logger plugin: argparse needs a callable, not "str | None".
            "type": str,
        },
    )
    token: str | None = field(
        default=None,
        metadata={
            "help": "Access token for the shared tier, not used yet.",
            "type": str,
        },
    )


def _digest_of(path: Path) -> tuple[str, int]:
    sha = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            sha.update(chunk)
            size += len(chunk)
    return sha.hexdigest(), size


def _read_pointer(path: Path) -> tuple[str, int] | None:
    """Hash and size of the pointer file at `path`, None when absent or malformed."""
    try:
        digest, _, size = path.read_text().strip().partition(" ")
    except (FileNotFoundError, NotADirectoryError):
        return None
    if len(digest) != _DIGEST_LEN or not _HEX.issuperset(digest) or not size.isdigit():
        return None
    return digest, int(size)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _symlink_stamped(target: Path, link: Path) -> None:
    """Replace `link` with an absolute symlink to `target`, its own mtime now."""
    link.parent.mkdir(parents=True, exist_ok=True)
    temp = link.with_name(f".{link.name}.{uuid.uuid4().hex}.lnk")
    temp.symlink_to(target)
    try:
        if link.is_dir() and not link.is_symlink():
            shutil.rmtree(link)
        temp.replace(link)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise
    os.utime(link, None, follow_symlinks=False)


class StorageProvider(StorageProviderBase):
    """Claims `pypsa-app:///<key><ext>` queries, served from the local tier."""

    def __post_init__(self) -> None:
        if not self.settings or not self.settings.root:
            msg = "the pypsa-app storage plugin needs --storage-pypsa-app-root"
            raise ValueError(msg)
        self.root = Path(self.settings.root)
        # The first link attempt is the per-run probe, a failure ends link mode.
        self.copy_mode = False

    @classmethod
    def example_queries(cls) -> list[ExampleQuery]:
        return [
            ExampleQuery(
                query=f"{SCHEME}:///{'0' * 64}.nc",
                description="An output cache entry in the local tier",
                type=QueryType.ANY,
            )
        ]

    def rate_limiter_key(self, query: str, operation: Operation) -> Any:  # noqa: ARG002
        return None

    def default_max_requests_per_second(self) -> float:
        return 1.0

    def use_rate_limiter(self) -> bool:
        return False

    @classmethod
    def is_valid_query(cls, query: str) -> StorageQueryValidationResult:
        parsed = urlparse(query)
        if parsed.scheme != SCHEME:
            return StorageQueryValidationResult(
                query=query, valid=False, reason=f"the scheme must be {SCHEME}://"
            )
        if parsed.netloc:
            return StorageQueryValidationResult(
                query=query,
                valid=False,
                reason=f"{SCHEME}:// with a host needs the shared tier, "
                "not available yet",
            )
        name = parsed.path.removeprefix("/")
        # Snakemake infers the provider from the bare cache location, no key yet.
        if not name:
            return StorageQueryValidationResult(query=query, valid=True)
        if "/" in name or name in {".", ".."}:
            return StorageQueryValidationResult(
                query=query,
                valid=False,
                reason="the query names at most one <key><ext>",
            )
        return StorageQueryValidationResult(query=query, valid=True)

    # Blob claim and pointer writes ---------------------------------------------

    def blob_path(self, digest: str) -> Path:
        return self.root / "objects" / digest[:2] / digest

    def claim_blob(self, source: Path, digest: str) -> Path:
        """Make `source`'s bytes the blob `digest`, hardlinked or copied."""
        blob = self.blob_path(digest)
        blob.parent.mkdir(parents=True, exist_ok=True)
        if not self.copy_mode:
            try:
                os.link(source, blob, follow_symlinks=True)
            except FileExistsError:
                pass
            except OSError:
                self.copy_mode = True
            else:
                blob.chmod(0o444)
                return blob
        if self.copy_mode:
            self._copy_blob(source, blob)
        # An existing blob re-chmodded refreshes its ctime for the logger.
        blob.chmod(0o444)
        return blob

    def _copy_blob(self, source: Path, blob: Path) -> None:
        scratch = self.root / "tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        temp = scratch / f"{uuid.uuid4().hex}.blob"
        try:
            with source.open("rb") as src, temp.open("wb") as dst:
                shutil.copyfileobj(src, dst, _CHUNK)
                dst.flush()
                os.fsync(dst.fileno())
            temp.chmod(0o444)
            try:
                os.link(temp, blob)
            except OSError as e:
                if e.errno != errno.EEXIST:
                    raise
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()

    def write_pointer(self, pointer: Path, digest: str, size: int) -> None:
        scratch = self.root / "tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        temp = scratch / f"{uuid.uuid4().hex}.ptr"
        temp.write_text(f"{digest} {size}\n")
        pointer.parent.mkdir(parents=True, exist_ok=True)
        temp.replace(pointer)

    def store_file(self, source: Path, pointer: Path) -> None:
        """Claim the blob of `source`, write its pointer, link `source` to the blob."""
        digest, size = _digest_of(source)
        blob = self.claim_blob(source, digest)
        self.write_pointer(pointer, digest, size)
        _symlink_stamped(blob, source)


class StorageObject(StorageObjectRead, StorageObjectWrite):
    """One cache entry, `index/<key><ext>` of the local tier."""

    provider: StorageProvider

    def _name(self) -> str:
        return urlparse(self.query).path.removeprefix("/")

    def local_suffix(self) -> str:
        return self._name()

    def _pointer(self) -> Path:
        return self.provider.root / "index" / self._name()

    def _old_entry(self) -> Path:
        return self.provider.root / OLD_CACHE_DIR / self._name()

    def _tree_pointers(self) -> dict[str, tuple[str, int] | None]:
        tree = self._pointer()
        return {
            str(p.relative_to(tree)): _read_pointer(p)
            for p in sorted(tree.rglob("*"))
            if p.is_file()
        }

    def _blob_present(self, digest: str) -> bool:
        return self.provider.blob_path(digest).exists()

    # Read side ------------------------------------------------------------------

    async def inventory(self, cache: IOCacheStorageInterface) -> None:  # noqa: ARG002
        return None

    def get_inventory_parent(self) -> str | None:
        return None

    def cleanup(self) -> None:
        return None

    def exists(self) -> bool:
        pointer = self._pointer()
        if pointer.is_dir():
            return self._tree_exists(pointer)
        parsed = _read_pointer(pointer)
        return parsed is not None and self._blob_present(parsed[0])

    def _tree_exists(self, tree: Path) -> bool:
        pointers = self._tree_pointers()
        if any(p is None or not self._blob_present(p[0]) for p in pointers.values()):
            return False
        old = self._old_entry()
        if old.is_dir():
            # The dedup pass writes pointers one file at a time.
            for path in old.rglob("*"):
                rel = str(path.relative_to(old))
                if (
                    path.name != TIMESTAMP_FILE
                    and path.is_file()
                    and rel not in pointers
                ):
                    return False
        return tree.is_dir()

    def mtime(self) -> float:
        return self._pointer().stat().st_mtime

    def size(self) -> int:
        pointer = self._pointer()
        if pointer.is_dir():
            return sum(p[1] for p in self._tree_pointers().values() if p)
        parsed = _read_pointer(pointer)
        if parsed is None:
            msg = f"no pointer for {self.print_query}"
            raise FileNotFoundError(msg)
        return parsed[1]

    def retrieve_object(self) -> None:
        local = self.local_path()
        pointer = self._pointer()
        if pointer.is_dir():
            _remove_path(local)
            local.mkdir(parents=True)
            for rel, parsed in self._tree_pointers().items():
                if parsed is None:
                    msg = f"bad pointer {rel} in {self.print_query}"
                    raise ValueError(msg)
                _symlink_stamped(self.provider.blob_path(parsed[0]), local / rel)
            return
        parsed = _read_pointer(pointer)
        if parsed is None:
            msg = f"no pointer for {self.print_query}"
            raise FileNotFoundError(msg)
        _remove_path(local)
        _symlink_stamped(self.provider.blob_path(parsed[0]), local)

    # Write side -----------------------------------------------------------------

    def store_object(self) -> None:
        local = self.local_path()
        if local.is_dir() and not local.is_symlink():
            self._store_directory(local)
            return
        pointer = self._pointer()
        if pointer.is_dir():
            shutil.rmtree(pointer)
        self.provider.store_file(local, pointer)

    def _store_directory(self, local: Path) -> None:
        provider = self.provider
        scratch = provider.root / "tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        tree = scratch / f"{uuid.uuid4().hex}.tree"
        tree.mkdir()
        try:
            for dirpath, _dirs, files in os.walk(local):
                for name in sorted(files):
                    path = Path(dirpath) / name
                    if name == TIMESTAMP_FILE or not path.is_file():
                        continue
                    provider.store_file(path, tree / path.relative_to(local))
            pointer = self._pointer()
            pointer.parent.mkdir(parents=True, exist_ok=True)
            _remove_path(pointer)
            tree.replace(pointer)
        except BaseException:
            shutil.rmtree(tree, ignore_errors=True)
            raise

    def remove(self) -> None:
        _remove_path(self._pointer())
