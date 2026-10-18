"""The events a report cell run yields: one started and one result per cell,
then a terminal end."""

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
