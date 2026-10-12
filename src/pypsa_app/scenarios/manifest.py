"""A scenario's on-disk layout and the row codec both directions share.

```
scenarios/<name>/
  scenario.yaml   ScenarioMeta: title, description, the URL to open, provenance
  rows.json       ScenarioRows: the project's rows as JSON-safe column dicts
  app_dir/        the project's `.pypsa-app/` tree minus run control files
  records/<rel>/  every network record dir the workdir held, each at its own
                  path relative to the workdir root (an upload under
                  `networks/`, or a workflow output anywhere else)
```

Rows are dumped column by column from the ORM (`dump_row`) and read back the
same way (`load_row`), ids and timestamps verbatim, so every file keyed by an
id (a report's markdown, a session dir, a figure bundle) still resolves after
restore. A column the current build no longer has fails the load by name:
the scenario predates a schema change and wants re-recording or a hand edit.
A network carries no row or path column at all: its record dir is copied
under `records/` at the same path it holds in the workdir, so a restore needs
no rebasing to make the scenario portable between data dirs.
"""

from __future__ import annotations

import enum
import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel, Field
from sqlalchemy import JSON, inspect

if TYPE_CHECKING:
    from pypsa_app.backend.database import Base

SCENARIO_FILE = "scenario.yaml"
ROWS_FILE = "rows.json"
# The scenario's hand-written check for the verify skill
# (.claude/skills/verify/SKILL.md): never recorded, kept across a re-record.
VERIFY_FILE = "verify.yaml"
APP_DIR_NAME = "app_dir"
# Private scenarios beside the committed ones, gitignored.
LOCAL_DIR_NAME = "local"
# Every record dir the workdir held, mirrored at its own workdir-relative path.
RECORDS_DIR_NAME = "records"
ALL = "all"

# The scenarios shipped with a source checkout; `SCENARIOS_DIR` overrides.
DEFAULT_SCENARIOS_ROOT = Path(__file__).resolve().parents[3] / "scenarios"

# A recorded scenario larger than this is unlikely to belong in the repo.
SIZE_WARNING_BYTES = 20 * 1024 * 1024


class ScenarioError(Exception):
    """A scenario that cannot be recorded or restored, with the reason."""


class UnknownColumnError(ScenarioError):
    """A recorded column the current model does not have."""

    def __init__(self, table: str, columns: set[str]) -> None:
        names = ", ".join(sorted(columns))
        super().__init__(
            f"rows.json has columns table {table!r} no longer has: {names}. "
            "The scenario predates a schema change; re-record it or edit the file."
        )


class RecordedFrom(BaseModel):
    """Provenance of a recording, for reading a stale scenario's history."""

    data_dir: str
    user_id: str
    app_version: str
    project_id: str


class ScenarioMeta(BaseModel):
    """The human-facing half of a scenario, `scenario.yaml`."""

    name: str
    title: str
    description: str | None = None
    # A path template; `{project}`, `{session}`, `{report}`, `{network}`
    # resolve to the restored ids (newest session and report, first network).
    open: str = "/projects/{project}"
    recorded_at: datetime
    recorded_from: RecordedFrom
    # Kept as a note only: the checkout is re-cloned, never shipped.
    workflow_sha: str | None = None
    notes: str | None = None


class SessionRows(BaseModel):
    """One session with its messages and monitors, in creation order."""

    session: dict[str, Any]
    messages: list[dict[str, Any]] = Field(default_factory=list)
    monitors: list[dict[str, Any]] = Field(default_factory=list)


class ScenarioRows(BaseModel):
    """The project's rows, `rows.json`, in insertion order.

    No `networks` row anymore: a network is a record dir discovered by
    scanning the workdir, not an ORM row, so it travels as a file under
    `RECORDS_DIR_NAME` instead. Pydantic ignores unknown fields by default, so
    a pre-existing recording's `networks` key is simply skipped on load.
    """

    project: dict[str, Any]
    reports: list[dict[str, Any]] = Field(default_factory=list)
    sessions: list[SessionRows] = Field(default_factory=list)


def scenarios_root() -> Path:
    """The directory scenario names resolve under."""
    override = os.environ.get("SCENARIOS_DIR")
    return Path(override).expanduser().resolve() if override else DEFAULT_SCENARIOS_ROOT


def is_scenario_dir(path: Path) -> bool:
    """Whether `path` holds a recorded scenario."""
    return (path / SCENARIO_FILE).is_file() and (path / ROWS_FILE).is_file()


def list_scenarios(root: Path | None = None) -> list[Path]:
    """Every scenario directory under `root`, by name."""
    base = root or scenarios_root()
    if not base.is_dir():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir() and is_scenario_dir(p))


def resolve_scenarios(specs: list[str], root: Path | None = None) -> list[Path]:
    """Scenario directories for the names or paths given; `all` expands to
    every scenario under the root. Unknown names raise `ScenarioError`."""
    base = root or scenarios_root()
    found: list[Path] = []
    for spec in specs:
        if spec == ALL:
            found.extend(list_scenarios(base))
            continue
        candidate = Path(spec).expanduser()
        if not is_scenario_dir(candidate):
            candidate = base / spec
        if not is_scenario_dir(candidate):
            msg = f"no scenario {spec!r} under {base} (and no such directory)"
            raise ScenarioError(msg)
        found.append(candidate.resolve())
    return found


def dump_row(obj: Base, *, exclude: frozenset[str] = frozenset()) -> dict[str, Any]:
    """An ORM row as a JSON-safe dict of its mapped columns."""
    mapper = inspect(type(obj))
    out: dict[str, Any] = {}
    for column in mapper.columns:
        key = column.key
        if key in exclude:
            continue
        out[key] = _jsonable(getattr(obj, key))
    return out


def load_row(model: type[Base], data: dict[str, Any]) -> dict[str, Any]:
    """Column values typed for `model(**values)`, refusing unknown keys."""
    mapper = inspect(model)
    columns = {c.key: c for c in mapper.columns}
    unknown = set(data) - set(columns)
    if unknown:
        raise UnknownColumnError(model.__tablename__, unknown)
    out: dict[str, Any] = {}
    for key, value in data.items():
        out[key] = _typed(columns[key].type, value)
    return out


def _jsonable(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return value.value
    return value


def _typed(column_type: Any, value: Any) -> Any:
    if value is None or isinstance(column_type, JSON):
        return value
    try:
        python_type = column_type.python_type
    except NotImplementedError:
        return value
    if python_type is uuid.UUID:
        return uuid.UUID(str(value))
    if python_type is datetime:
        return datetime.fromisoformat(value)
    if isinstance(python_type, type) and issubclass(python_type, enum.Enum):
        return python_type(value)
    return value


def read_meta(path: Path) -> ScenarioMeta:
    """`scenario.yaml` of the scenario at `path`."""
    raw = yaml.safe_load((path / SCENARIO_FILE).read_text())
    return ScenarioMeta.model_validate(raw)


def write_meta(path: Path, meta: ScenarioMeta) -> None:
    """Write `scenario.yaml`, keys in declaration order for a readable diff."""
    text = yaml.safe_dump(meta.model_dump(mode="json"), sort_keys=False)
    (path / SCENARIO_FILE).write_text(text)


def read_rows(path: Path) -> ScenarioRows:
    """`rows.json` of the scenario at `path`."""
    return ScenarioRows.model_validate_json((path / ROWS_FILE).read_text())


def write_rows(path: Path, rows: ScenarioRows) -> None:
    """Write `rows.json`, indented so a hand edit stays reviewable."""
    (path / ROWS_FILE).write_text(json.dumps(rows.model_dump(), indent=1) + "\n")


def tree_size(path: Path) -> int:
    """Bytes on disk under `path`."""
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
