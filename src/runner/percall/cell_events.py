"""The events a report cell run yields, per-cell start and result then an end."""

from dataclasses import dataclass
from typing import Any, Literal

type CellOutcome = Literal["done", "error", "timeout"]


@dataclass(frozen=True)
class CellStarted:
    index: int
    hash: str


@dataclass(frozen=True)
class CellResult:
    index: int
    hash: str
    ok: bool
    outputs: list[dict[str, Any]]


@dataclass(frozen=True)
class CellRunEnd:
    outcome: CellOutcome
    detail: str | None


type CellEvent = CellStarted | CellResult | CellRunEnd
