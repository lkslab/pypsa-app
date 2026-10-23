"""Layer 1's state: the digest the figure questions are asked over. Pure.

`build_digest` renders `DigestInputs` as the text the decision model reads:
the mode and what triggered it, the stage, the settled and open specs keys,
the landing lines, the board with the turn each entry was added, the last
`TURNS_KEPT` turns and the candidates by alias with the question each
answers. Turn texts are cut to `MESSAGE_BUDGET` characters each and the
digest to `TOTAL_BUDGET` in all, dropping the oldest turn first (the
retitle's drift check keeps the same budgets). The database reader that
fills `DigestInputs` lives beside the ranker, not here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.turn import Stage
    from pypsa_app.backend.services.agent.figures.candidates import Candidate
    from pypsa_app.backend.services.agent.figures.gate import Mode

# Chars kept per turn, and in all (well under the decision model's 32k
# tokens): `services/agent/retitle.py`'s STATE_MESSAGE_BUDGET / STATE_TOTAL_BUDGET.
MESSAGE_BUDGET: Final = 1500
TOTAL_BUDGET: Final = 24_000
# Turns the digest carries, newest last.
TURNS_KEPT: Final = 6

_MODE_LINES: Final = {
    "seed": "a network has just arrived and nothing has been said about it",
    "event": "a run has just finished during the conversation",
    "turn": "the user has just sent a message and the assistant is replying",
}


@dataclass(frozen=True)
class Turn:
    role: str
    """`user` or `assistant`."""
    text: str


@dataclass(frozen=True)
class BoardLine:
    """One figure already on a board: a network's Results or a study's Inputs."""

    title: str
    scope_name: str
    origin: str
    turn_added: int | None = None
    """The answered turn the entry was added on, None when seeded."""


@dataclass(frozen=True)
class DigestInputs:
    mode: Mode
    stage: Stage
    candidates: Sequence[Candidate]
    trigger: str | None = None
    """What set the decision off, e.g. the finished run's name."""
    settled_keys: Sequence[str] = ()
    open_keys: Sequence[str] = ()
    landing: Sequence[str] = ()
    board: Sequence[BoardLine] = ()
    turns: Sequence[Turn] = ()
    """Oldest first; only the last `TURNS_KEPT` reach the digest."""


def _board_line(entry: BoardLine) -> str:
    when = "seeded" if entry.turn_added is None else f"added turn {entry.turn_added}"
    return f"- {entry.title} ({entry.scope_name}): {when}, {entry.origin}"


def _candidate_line(candidate: Candidate) -> str:
    notes: list[str] = []
    if candidate.novelty < 1.0:
        notes.append("an older version is on the board")
    if candidate.inputs_open > 0.0:
        notes.append("its inputs are still open in the specs")
    suffix = f" [{'; '.join(notes)}]" if notes else ""
    return (
        f"{candidate.alias}: {candidate.name} ({candidate.scope_name}): "
        f"{candidate.role}{suffix}"
    )


def _turn_line(turn: Turn) -> str:
    text = " ".join(turn.text.split())
    return f"{turn.role}: {text[:MESSAGE_BUDGET]}"


def build_digest(inputs: DigestInputs) -> str:
    """The digest text, within the budgets."""
    trigger = f" ({inputs.trigger})" if inputs.trigger else ""
    head = [
        f"Mode: {inputs.mode}, {_MODE_LINES[inputs.mode]}{trigger}.",
        f"Stage: {inputs.stage}.",
    ]
    if inputs.settled_keys or inputs.open_keys:
        settled = ", ".join(inputs.settled_keys) or "none"
        open_ = ", ".join(inputs.open_keys) or "none"
        head.append(f"Specs settled: {settled}. Still open: {open_}.")
    if inputs.landing:
        head.append("Landing:")
        head.extend(f"- {line}" for line in inputs.landing)
    head.append("On the Results board already:")
    if inputs.board:
        head.extend(_board_line(entry) for entry in inputs.board)
    else:
        head.append("- nothing")
    tail = ["Candidates:"]
    tail.extend(_candidate_line(c) for c in inputs.candidates)

    turns = [_turn_line(t) for t in inputs.turns[-TURNS_KEPT:] if t.text.strip()]
    fixed = len("\n".join(head)) + len("\nRecent turns:\n") + len("\n".join(tail))
    total = fixed + sum(len(line) + 1 for line in turns)
    while turns and total > TOTAL_BUDGET:
        total -= len(turns.pop(0)) + 1
    body = ["Recent turns:", *turns] if turns else []
    return "\n".join([*head, *body, *tail])


__all__ = [
    "MESSAGE_BUDGET",
    "TOTAL_BUDGET",
    "TURNS_KEPT",
    "BoardLine",
    "DigestInputs",
    "Turn",
    "build_digest",
]
