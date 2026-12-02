"""Configs and runs of a model: the setups it was run with and their solved files.

Two strict YAML kinds under `models/<id>/`:

    configs/<config>.yaml   ConfigEntry: a model setup, a root with its config
                            mapping or a variation `based_on` a root with `changes`
    runs/<run name>.yaml    RunEntry: one execution of a config, its weather year,
                            status and solved files with size and SHA-256

A run's name equals its folder under the checkout's `results/`. A config's status
is derived from its runs (`config_status`). `Knowledge.configs()`, `.config()`,
`.runs()` and `.run()` read them.

`python -m knowledge.runs --root <checkout> --run <name>` prints the `files:`
block of a run entry from `results/<name>/networks/solved_*.nc`.
"""

import argparse
import hashlib
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import Field, model_validator

from knowledge.cards import _Card

Foresight = Literal["overnight", "myopic", "perfect"]
RunStatus = Literal["solved", "solving", "proposed"]
ConfigStatus = RunStatus

# The fields a root config states and a variation inherits when it leaves them None.
SUMMARY_FIELDS = (
    "countries",
    "regions",
    "resolution",
    "sectors",
    "foresight",
    "horizons",
    "carbon",
)
_INHERITED = (*SUMMARY_FIELDS, "provides")
_SOLVED_FILE = re.compile(r"^solved_(\d{4})\.nc$")
_CHUNK = 1 << 20


class Change(_Card):
    """One config key a variation sets differently from its parent, and why."""

    key: str
    value: Any
    why: str


class Estimate(_Card):
    """What one execution of a config costs."""

    cpu_hours: float | None = None
    wall_hours: float | None = None
    memory_gb: float | None = None


class ConfigEntry(_Card):
    """A model setup: a root config with its mapping, or a variation of one."""

    id: str
    title: str
    description: str
    based_on: str | None = None
    changes: list[Change] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    countries: int | None = None
    regions: int | None = None
    resolution: str | None = None
    sectors: list[str] | None = None
    foresight: Foresight | None = None
    horizons: list[int] | None = None
    carbon: str | None = None
    provides: list[str] | None = None
    limitations: list[str] = Field(default_factory=list)
    estimate: Estimate = Field(default_factory=Estimate)

    @model_validator(mode="after")
    def _root_or_variation(self) -> Self:
        if self.based_on is None:
            missing = [name for name in SUMMARY_FIELDS if getattr(self, name) is None]
            if missing:
                msg = f"a root config needs {', '.join(missing)}"
                raise ValueError(msg)
            if self.changes:
                msg = "a root config has no changes; a variation names based_on"
                raise ValueError(msg)
        else:
            if not self.changes:
                msg = "a variation needs changes"
                raise ValueError(msg)
            if self.config:
                msg = "a variation has no config mapping, only changes"
                raise ValueError(msg)
        return self

    def resolved(self, parent: "ConfigEntry") -> "ConfigEntry":
        """This variation with the fields it leaves None taken from `parent`."""
        fields = {
            name: getattr(parent, name)
            for name in _INHERITED
            if getattr(self, name) is None
        }
        own = self.estimate.model_dump(exclude_none=True)
        fields["estimate"] = Estimate(**{**parent.estimate.model_dump(), **own})
        return self.model_copy(update=fields)


class RunFile(_Card):
    """One solved file of a run, relative to the checkout root."""

    path: str
    horizon: int | None = None
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RunEntry(_Card):
    """One execution of a config: its weather year, state and solved files."""

    id: str
    config: str
    weather_year: int
    workflow_ref: str | None = None
    status: RunStatus
    solved: date | None = None
    files: list[RunFile] = Field(default_factory=list)
    known_issues: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _files_match_status(self) -> Self:
        if self.status == "solved" and (not self.files or self.solved is None):
            msg = "a solved run needs files and a solved date"
            raise ValueError(msg)
        if self.status == "proposed" and self.files:
            msg = "a proposed run has no files"
            raise ValueError(msg)
        return self

    @property
    def horizons(self) -> list[int]:
        """The horizons of its files, in file order."""
        return [f.horizon for f in self.files if f.horizon is not None]


def config_status(runs: list[RunEntry]) -> ConfigStatus:
    """A config's status from its runs: solved if any is, proposed without runs."""
    statuses = {run.status for run in runs}
    for status in ("solved", "solving"):
        if status in statuses:
            return status
    return "proposed"


def solved_files(root: Path, run: str) -> list[RunFile]:
    """The `RunFile` of each `results/<run>/networks/solved_<year>.nc` under
    `root`, by horizon, hashed from the bytes as stored."""
    networks = root / "results" / run / "networks"
    found: list[RunFile] = []
    for path in sorted(networks.glob("solved_*.nc")):
        match = _SOLVED_FILE.match(path.name)
        if match is None:
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(_CHUNK):
                digest.update(chunk)
        found.append(
            RunFile(
                path=path.relative_to(root).as_posix(),
                horizon=int(match.group(1)),
                size=path.stat().st_size,
                sha256=digest.hexdigest(),
            )
        )
    return sorted(found, key=lambda f: f.horizon or 0)


def files_block(files: list[RunFile]) -> str:
    """The `files:` YAML block of a run entry."""
    rows = [f.model_dump(exclude_none=True) for f in files]
    return yaml.safe_dump({"files": rows}, sort_keys=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m knowledge.runs",
        description="Print the files: block of a run entry with size and SHA-256.",
    )
    parser.add_argument("--root", type=Path, required=True, help="model checkout")
    parser.add_argument("--run", required=True, help="run name under results/")
    args = parser.parse_args(argv)
    files = solved_files(args.root, args.run)
    if not files:
        sys.stderr.write(
            f"no results/{args.run}/networks/solved_*.nc under {args.root}\n"
        )
        return 1
    sys.stdout.write(files_block(files))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
