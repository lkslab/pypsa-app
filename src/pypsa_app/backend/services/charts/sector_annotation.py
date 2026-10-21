"""Classify a record's carriers into sectors with the decision model, once.

Every carrier of a record (bus carriers and the carriers of every component
type) is one `choice` question to the decision model, asked with its context:
what kind of thing it is, how many members it has and which bus carriers it
draws from and feeds. The state the questions share names the record's bus
carriers, the sector rubric (`charts.sectors.SECTOR_RUBRIC`) and the placement
rules. The answers are written as the record's `sectors` annotation
(`kernel.record.write_annotation`), which the record profile reads from then
on and which every chart cache keys on through the record state.

Code and decision-model requests only: no chat model is involved, and when the
decision model cannot be reached the classification fails with that reason
(`JevError`) and the charts keep the name rules.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pandas as pd
from pydantic import BaseModel

from pypsa_app.backend.kernel.record import (
    read_annotation,
    record_version,
    write_annotation,
)
from pypsa_app.backend.schemas.decision import ChoiceAnswer, ChoiceQuestion
from pypsa_app.backend.services.agent.jev import JevError, ask_jev
from pypsa_app.backend.services.charts.profile import (
    SECTORS_ANNOTATION,
    SECTORS_FORMAT,
    UNSURE,
    record_profile,
)
from pypsa_app.backend.services.charts.sectors import (
    PLACEMENT_RULES,
    SECTOR_OPTIONS,
    SECTOR_RUBRIC,
)
from recordstats.views import record_sql

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    import httpx

    from pypsa_app.backend.schemas.turn import ModelConfig
    from pypsa_app.backend.services.charts.profile import RecordProfile

# Questions per request: the state is a couple of thousand tokens and each
# question under a hundred, well inside the decision model's 32k context.
BATCH = 40
# One request's budget; a batch is forty short questions.
REQUEST_SECONDS = 60.0
# Users and members listed per bus carrier in the state, to bound its size.
_USERS_SHOWN = 12
_NOT_A_USER = frozenset({"Bus", "Carrier"})


@dataclass(frozen=True)
class CarrierContext:
    """One carrier as the decision model is told about it."""

    name: str
    kinds: tuple[str, ...]
    """The component types using the carrier, or `("Bus",)` for a bus carrier."""
    members: int
    inputs: tuple[str, ...]
    """Bus carriers drawn from (a link's input ports), or attached to (one port)."""
    outputs: tuple[str, ...]
    """Bus carriers fed (a link's output ports)."""
    unit: str | None = None
    mass: bool = False
    users: tuple[str, ...] = ()

    @property
    def is_bus(self) -> bool:
        return self.kinds == ("Bus",)


class SectorChoice(BaseModel, frozen=True):
    sector: str
    confidence: float
    probability: float


class SectorAnnotation(BaseModel, frozen=True):
    """What `annotate_sectors` writes: the `sectors` annotation's payload."""

    format: int = SECTORS_FORMAT
    source_version: str
    model: str
    cost: float | None
    created_at: str
    options: tuple[str, ...] = SECTOR_OPTIONS
    sectors: dict[str, SectorChoice]

    @property
    def unsure(self) -> tuple[str, ...]:
        return tuple(
            sorted(n for n, c in self.sectors.items() if c.confidence < UNSURE)
        )


def carrier_contexts(record: Path, profile: RecordProfile) -> list[CarrierContext]:
    """Every carrier of `record` with its context, bus carriers first, sorted."""
    contexts: list[CarrierContext] = [
        CarrierContext(
            name=bus.name,
            kinds=("Bus",),
            members=bus.bus_count,
            inputs=(),
            outputs=(),
            unit=bus.unit,
            mass=bus.mass,
            users=bus.carriers,
        )
        for bus in profile.bus_carriers
    ]
    kinds: dict[str, set[str]] = {}
    members: dict[str, int] = {}
    inputs: dict[str, set[str]] = {}
    outputs: dict[str, set[str]] = {}
    with record_sql(record) as sql:
        bus_view = sql.static("Bus") if "Bus" in sql.components else None
        for component in sorted(sql.components - _NOT_A_USER):
            if "carrier" not in sql.static_columns(component):
                continue
            view = sql.static(component)
            counts = sql.query(
                f"SELECT carrier, count(*) AS n FROM {view} GROUP BY carrier"  # noqa: S608 our own view name
            )
            for carrier, n in zip(counts["carrier"], counts["n"], strict=True):
                if not isinstance(carrier, str) or not carrier:
                    continue
                kinds.setdefault(carrier, set()).add(component)
                members[carrier] = members.get(carrier, 0) + int(n)
            if bus_view is None or component not in sql.connections:
                continue
            ports = sql.query(
                "SELECT DISTINCT s.carrier AS carrier, c.role AS role, "  # noqa: S608
                "b.carrier AS bus_carrier "
                f"FROM {sql.connections_of(component)} c "
                f"JOIN {view} s ON s.name = c.name "
                f"JOIN {bus_view} b ON b.name = c.bus"
            )
            for carrier, role, bus_carrier in zip(
                ports["carrier"], ports["role"], ports["bus_carrier"], strict=True
            ):
                if not isinstance(carrier, str) or pd.isna(bus_carrier):
                    continue
                side = outputs if role == "output" else inputs
                side.setdefault(str(carrier), set()).add(str(bus_carrier))
    bus_names = {c.name for c in contexts}
    for carrier in sorted(kinds):
        if carrier in bus_names:
            continue
        contexts.append(
            CarrierContext(
                name=carrier,
                kinds=tuple(sorted(kinds[carrier])),
                members=members[carrier],
                inputs=tuple(sorted(inputs.get(carrier, ()))),
                outputs=tuple(sorted(outputs.get(carrier, ()))),
            )
        )
    return contexts


def _listed(names: Sequence[str]) -> str:
    shown = ", ".join(names[:_USERS_SHOWN])
    more = len(names) - _USERS_SHOWN
    return f"{shown} and {more} more" if more > 0 else shown


def build_state(profile: RecordProfile, contexts: Sequence[CarrierContext]) -> str:
    """The text every question is asked over: the record, its bus carriers,
    the sector rubric and the placement rules."""
    lines = [
        (
            "A PyPSA energy system model: "
            f"{profile.bus_count} buses, {profile.snapshot_count} snapshots, "
            f"{'solved' if profile.solved else 'not solved'}."
        ),
        "",
        "Bus carriers (what the buses carry) and the carriers attached to them:",
    ]
    for bus in (c for c in contexts if c.is_bus):
        what = (
            f"mass ({bus.unit})"
            if bus.mass and bus.unit
            else ("mass" if bus.mass else "energy")
        )
        users = f"; used by {_listed(bus.users)}" if bus.users else ""
        lines.append(f"- {bus.name}: {what}, {bus.members} buses{users}")
    lines += ["", "Sectors to choose from:"]
    lines += [f"- {sector}: {SECTOR_RUBRIC[sector]}" for sector in SECTOR_OPTIONS]
    lines += ["", PLACEMENT_RULES]
    return "\n".join(lines)


def describe(context: CarrierContext) -> str:
    """One carrier's context, the body of its question."""
    if context.is_bus:
        what = (
            f"mass ({context.unit})"
            if context.mass and context.unit
            else ("mass" if context.mass else "energy")
        )
        users = f", used by {_listed(context.users)}" if context.users else ""
        return (
            f'Carrier "{context.name}": a bus carrier, {what}, '
            f"{context.members} buses{users}."
        )
    kinds = " and ".join(context.kinds)
    members = f"{context.members} member{'s' if context.members != 1 else ''}"
    where = ""
    if context.inputs and context.outputs:
        where = f", from {', '.join(context.inputs)} into {', '.join(context.outputs)}"
    elif context.inputs or context.outputs:
        where = f", on {', '.join(context.inputs or context.outputs)}"
    return f'Carrier "{context.name}": a {kinds} carrier ({members}){where}.'


def build_questions(contexts: Sequence[CarrierContext]) -> dict[str, ChoiceQuestion]:
    """One `choice` question per carrier, keyed `c<i>` in `contexts` order."""
    return {
        f"c{i}": ChoiceQuestion(
            type="choice",
            instructions=f"{describe(context)} Which sector does it belong to?",
            options=list(SECTOR_OPTIONS),
        )
        for i, context in enumerate(contexts)
    }


async def classify(
    contexts: Sequence[CarrierContext],
    state: str,
    config: ModelConfig,
    *,
    http: httpx.AsyncClient | None = None,
) -> tuple[dict[str, SectorChoice], float | None]:
    """Ask the decision model about every context, `BATCH` questions a request,
    returning each carrier's choice and the summed cost. Raises `JevError`."""
    questions = build_questions(contexts)
    keys = list(questions)
    by_key = {f"c{i}": context for i, context in enumerate(contexts)}
    choices: dict[str, SectorChoice] = {}
    cost: float | None = None
    for start in range(0, len(keys), BATCH):
        batch = {k: questions[k] for k in keys[start : start + BATCH]}
        response = await ask_jev(
            config, state, batch, http=http, seconds=REQUEST_SECONDS
        )
        for key, answer in response.answers.items():
            if not isinstance(answer, ChoiceAnswer):
                msg = "the decision model answered a sector question with another type"
                raise JevError(msg)
            probability = answer.probabilities.get(answer.choice, 0.0)
            choices[by_key[key].name] = SectorChoice(
                sector=answer.choice,
                # The model's own confidence when it reports one, else the
                # share of the mass the chosen sector got.
                confidence=(
                    answer.confidence if answer.confidence is not None else probability
                ),
                probability=probability,
            )
        if response.cost is not None:
            cost = (cost or 0.0) + response.cost
    return choices, cost


def annotate_sectors(
    record: Path, config: ModelConfig, *, http: httpx.AsyncClient | None = None
) -> SectorAnnotation:
    """Classify every carrier of `record` and write the `sectors` annotation.

    Synchronous, for a task body; nothing is written when the decision model
    fails (`JevError`).
    """
    profile = record_profile(record)
    contexts = carrier_contexts(record, profile)
    state = build_state(profile, contexts)
    choices, cost = asyncio.run(classify(contexts, state, config, http=http))
    annotation = SectorAnnotation(
        source_version=record_version(record),
        model=config.model,
        cost=cost,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        sectors=choices,
    )
    write_annotation(record, SECTORS_ANNOTATION, annotation.model_dump(mode="json"))
    return annotation


def annotation_current(record: Path) -> bool:
    """Whether `record` carries a `sectors` annotation of this format written
    for its current manifest."""
    raw: Mapping[str, Any] | None = read_annotation(record, SECTORS_ANNOTATION)
    return (
        raw is not None
        and raw.get("format") == SECTORS_FORMAT
        and raw.get("source_version") == record_version(record)
    )


__all__ = [
    "BATCH",
    "CarrierContext",
    "SectorAnnotation",
    "SectorChoice",
    "annotate_sectors",
    "annotation_current",
    "build_questions",
    "build_state",
    "carrier_contexts",
    "classify",
    "describe",
]
