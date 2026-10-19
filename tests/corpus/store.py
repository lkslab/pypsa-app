"""The corpus store: built records by slug, skipping cleanly when one is not built.

`CorpusStore.slugs()` reads only the manifest, so test collection is stable
with or without a corpus on disk. `get()` is where a missing record turns into
a skip, or a failure when `CHART_CORPUS_REQUIRED=1` says the run must have the
corpus (the sweep target sets it).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from pypsa_app.backend.kernel.record import RECORD_SUFFIX, is_record_dir
from tests.corpus.manifest import CorpusEntry, CorpusManifest, load_manifest

DIR_ENV = "CHART_CORPUS_DIR"
REQUIRED_ENV = "CHART_CORPUS_REQUIRED"

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = _REPO_ROOT / "data" / "chart-corpus"


@dataclass(frozen=True)
class CorpusRecord:
    """One built corpus record: its slug, record directory and manifest entry."""

    slug: str
    path: Path
    entry: CorpusEntry


class CorpusStore:
    """The records of `manifest` under `root`, by slug."""

    def __init__(self, root: Path, manifest: CorpusManifest) -> None:
        self.root = root
        self.manifest = manifest

    def slugs(self) -> tuple[str, ...]:
        """Every manifest slug in manifest order; touches no file."""
        return self.manifest.slugs

    def path_of(self, slug: str) -> Path:
        """Where `slug`'s record lives, built or not."""
        self.manifest.get(slug)
        return self.root / f"{slug}{RECORD_SUFFIX}"

    def available(self) -> tuple[str, ...]:
        """The slugs whose record directory is built, in manifest order."""
        return tuple(slug for slug in self.slugs() if is_record_dir(self.path_of(slug)))

    def get(self, slug: str) -> CorpusRecord:
        """The built record for `slug`.

        Skips the calling test when the record is not built, unless
        `CHART_CORPUS_REQUIRED=1`, which fails it instead; a `large` entry
        always skips, since the default build leaves it out. A slug the manifest
        lacks is a `KeyError`: that is a wrong test, not a missing build.
        """
        entry = self.manifest.get(slug)
        path = self.path_of(slug)
        if not is_record_dir(path):
            reason = f"corpus record {slug} not built: make chart-corpus"
            if entry.large:
                # `make chart-corpus` skips large entries by design (see the
                # Makefile), so their absence is never a failure of a sweep
                pytest.skip(f"{reason} --only {slug}")
            if required():
                pytest.fail(reason)
            pytest.skip(reason)
        return CorpusRecord(slug=slug, path=path, entry=entry)


def required() -> bool:
    """Whether a missing corpus record fails the test instead of skipping it."""
    return os.environ.get(REQUIRED_ENV, "") == "1"


def corpus_root() -> Path:
    """The corpus directory: `CHART_CORPUS_DIR`, else `<repo>/data/chart-corpus`."""
    configured = os.environ.get(DIR_ENV)
    return Path(configured).expanduser() if configured else DEFAULT_ROOT


@pytest.fixture(scope="session")
def corpus_store() -> CorpusStore:
    """The corpus store over `corpus_root()` and the checked-in manifest."""
    return CorpusStore(corpus_root(), load_manifest())
