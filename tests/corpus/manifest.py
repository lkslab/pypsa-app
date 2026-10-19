"""The chart corpus manifest, `tests/corpus/manifest.yaml`, as typed entries.

One record per entry, keyed by its slug, which is also the record's directory
name under the corpus root (`<slug>.record`). An entry's `origin` says where
the network comes from; its `stresses` name the profile predicates the record
is in the corpus to exercise, drawn from the closed `STRESSES` vocabulary so a
test can filter on them without a second list of names.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

MANIFEST = Path(__file__).resolve().parent / "manifest.yaml"

# The profile predicates an entry may claim. A claim is checked against the
# built record before it lands in the manifest, never aspirational.
STRESSES: frozenset[str] = frozenset(
    {
        "solved",
        "unsolved",
        "multi_period",
        "stochastic",
        "sectors",
        "mass_bus_carriers",
        "many_bus_carriers",
        "storage",
        "non_european",
        "multi_country",
        "weighted_snapshots",
        "step_30min",
        "step_3h",
        "step_8h",
        "hourly_year",
        "single_day",
        "unit_level",
        "large",
        "horizon",
        "no_colours",
        "single_bus",
    }
)

OriginKind = Literal["local", "url", "pypsa-example", "builder"]
CorpusKind = Literal["sector", "elec", "market", "example", "synthetic"]

SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]*$"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CALLABLE = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*(\['[^']+'\])?$")


class CorpusOrigin(BaseModel, frozen=True, extra="forbid"):
    """Where an entry's network comes from, one field set per `kind`.

    `local`: `path`, repo-relative or starting with `~`; absent on a machine is
    a skip, never an error. `url`: `url`, its `sha256` once observed, and
    `member` when the download is an archive holding the network. `pypsa-example`:
    `name`, fetched through `tests.helpers.networks.example_network`. `builder`:
    `callable`, `module:name` or `module:name['key']`, called with no arguments
    to return a `pypsa.Network`.
    """

    kind: OriginKind
    path: str | None = None
    url: str | None = None
    sha256: str | None = None
    member: str | None = None
    name: str | None = None
    callable: str | None = None

    @model_validator(mode="after")
    def _fields_match_kind(self) -> CorpusOrigin:
        required = {
            "local": ("path",),
            "url": ("url",),
            "pypsa-example": ("name",),
            "builder": ("callable",),
        }[self.kind]
        allowed = set(required)
        if self.kind == "url":
            allowed |= {"sha256", "member"}
        given = {
            name
            for name in ("path", "url", "sha256", "member", "name", "callable")
            if getattr(self, name) is not None
        }
        if missing := set(required) - given:
            msg = f"origin kind {self.kind!r} needs {sorted(missing)}"
            raise ValueError(msg)
        if stray := given - allowed:
            msg = f"origin kind {self.kind!r} does not take {sorted(stray)}"
            raise ValueError(msg)
        if self.sha256 is not None and not _SHA256.match(self.sha256):
            msg = "sha256 must be 64 lowercase hex digits"
            raise ValueError(msg)
        if self.callable is not None and not _CALLABLE.match(self.callable):
            msg = "callable must look like module:name or module:name['key']"
            raise ValueError(msg)
        return self

    def describe(self) -> str:
        """The origin as one string, what the record's stamp keeps as `source_path`."""
        if self.kind == "local":
            return str(self.path)
        if self.kind == "url":
            return f"{self.url}#{self.member}" if self.member else str(self.url)
        if self.kind == "pypsa-example":
            return f"pypsa-example:{self.name}"
        return f"builder:{self.callable}"


class CorpusEntry(BaseModel, frozen=True, extra="forbid"):
    """One corpus network and what it is in the corpus to stress."""

    slug: str = Field(pattern=SLUG_PATTERN)
    title: str = Field(min_length=1)
    origin: CorpusOrigin
    licence: str = Field(min_length=1)
    kind: CorpusKind
    region: str = Field(min_length=1)
    solved: bool
    size_mb: float = Field(ge=0)
    stresses: tuple[str, ...]
    # Costly to build: `scripts/build_chart_corpus.py --skip-large` leaves it out.
    large: bool = False
    notes: str | None = None

    @model_validator(mode="after")
    def _stresses_known(self) -> CorpusEntry:
        if unknown := [s for s in self.stresses if s not in STRESSES]:
            msg = f"{self.slug}: unknown stresses {unknown}"
            raise ValueError(msg)
        if len(set(self.stresses)) != len(self.stresses):
            msg = f"{self.slug}: stresses repeat"
            raise ValueError(msg)
        if self.large != ("large" in self.stresses):
            msg = f"{self.slug}: `large` and the `large` stress must agree"
            raise ValueError(msg)
        solved_claim = "solved" in self.stresses
        unsolved_claim = "unsolved" in self.stresses
        if (solved_claim and not self.solved) or (unsolved_claim and self.solved):
            msg = f"{self.slug}: `solved` and the solved/unsolved stress disagree"
            raise ValueError(msg)
        return self


class CorpusManifest(BaseModel, frozen=True, extra="forbid"):
    """The whole manifest: a version and its entries in file order."""

    version: Literal[1]
    records: tuple[CorpusEntry, ...]

    @model_validator(mode="after")
    def _slugs_unique(self) -> CorpusManifest:
        seen: set[str] = set()
        for entry in self.records:
            if entry.slug in seen:
                msg = f"slug {entry.slug!r} appears twice"
                raise ValueError(msg)
            seen.add(entry.slug)
        return self

    @property
    def slugs(self) -> tuple[str, ...]:
        """Every slug, in manifest order."""
        return tuple(entry.slug for entry in self.records)

    def get(self, slug: str) -> CorpusEntry:
        """The entry for `slug`; `KeyError` for a slug the manifest lacks."""
        for entry in self.records:
            if entry.slug == slug:
                return entry
        raise KeyError(slug)


def load_manifest(path: Path = MANIFEST) -> CorpusManifest:
    """Read and validate the manifest at `path`."""
    return CorpusManifest.model_validate(yaml.safe_load(path.read_text()))
