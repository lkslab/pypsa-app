"""Replay the ranker over a recorded conversation and score its timing.

The evaluation the design asks for (lkslab/pypsa-app#495, PITCH-style): a
labeller marks, per candidate figure of a conversation, the ideal assistant
turn to show it, an acceptable window, or never. `replay` runs layers 0 to 2
turn by turn under the live condition (only the messages before each reply,
the board being what the replay itself fired earlier) and `score_replay`
reports best-turn accuracy, the too-early rate, figures per ten turns and
silence precision. `fit` runs a small grid over the gate's constants. No
database: the rows come off a record directory, the turns off a transcript.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import yaml

from pypsa_app.backend.services.agent.figures.candidates import (
    CandidateInput,
    build_candidates,
)
from pypsa_app.backend.services.agent.figures.digest import (
    BoardLine,
    DigestInputs,
    Turn,
    build_digest,
)
from pypsa_app.backend.services.agent.figures.gate import (
    DEFAULT_CONSTANTS,
    GateConstants,
    GateContext,
    gate,
    score,
)
from pypsa_app.backend.services.agent.figures.questions import build_questions
from pypsa_app.backend.services.charts.board import fingerprint
from pypsa_app.backend.services.charts.ledger import record_rows

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.boards import LedgerRow
    from pypsa_app.backend.schemas.decision import DecisionAnswer
    from pypsa_app.backend.schemas.turn import Stage
    from pypsa_app.backend.services.agent.figures.gate import Mode
    from pypsa_app.backend.services.agent.figures.provider import Decider

__all__ = [
    "Label",
    "Placement",
    "ReplayResult",
    "ReplaySpec",
    "fit",
    "load_spec",
    "replay",
    "score_replay",
]

# The constants the default grid varies, each with its values.
GRID: dict[str, tuple[float, ...]] = {
    "early_extra": (0.0, 0.25),
    "f0": (0.2, 0.3, 0.4),
    "tau": (2.0, 3.0, 5.0),
    "margin_floor": (0.03, 0.05, 0.1),
    "tau_ref": (0.15, 0.25, 0.35),
}
# A fit keeps the recall that stays under this too-early rate.
TOO_EARLY_CAP = 0.10


@dataclass(frozen=True)
class Label:
    """When a candidate should have shown: an ideal turn and a window, or never."""

    ideal: int | None = None
    window: tuple[int, int] | None = None

    @property
    def never(self) -> bool:
        return self.ideal is None and self.window is None

    def accepts(self, turn: int) -> bool:
        if self.window is not None:
            return self.window[0] <= turn <= self.window[1]
        return self.ideal is not None and turn == self.ideal

    def early(self, turn: int) -> bool:
        start = self.window[0] if self.window is not None else self.ideal
        return start is not None and turn < start


@dataclass(frozen=True)
class ReplaySpec:
    """One labelled conversation over one record."""

    rows: Sequence[LedgerRow]
    """The ledger rows of the record, the candidates' source."""
    messages: Sequence[Turn]
    """The whole conversation in order, user and assistant texts."""
    labels: Mapping[str, Label]
    """Per candidate row id; a row without a label counts as never."""
    seed_turns: frozenset[int] = frozenset()
    """Assistant turns (1-based) at which a network had just arrived."""
    event_turns: frozenset[int] = frozenset()
    """Assistant turns at which a run had just finished."""
    stage: Stage = "post-oracle"
    topic_plot_ids: Sequence[str] = ()
    topic: str | None = None
    name: str = "replay"

    @property
    def turns(self) -> int:
        return sum(1 for m in self.messages if m.role == "assistant")


@dataclass(frozen=True)
class Placement:
    turn: int
    row_id: str
    tier: str
    value: float


@dataclass
class ReplayResult:
    spec: ReplaySpec
    constants: GateConstants
    placements: list[Placement] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    """Per turn: mode, the candidates' values, the gate's terms, what fired."""
    provider_failures: int = 0

    @property
    def metrics(self) -> dict[str, float]:
        return score_replay(self.spec, self.placements)


def _inputs(rows: Iterable[LedgerRow]) -> list[CandidateInput]:
    return [
        CandidateInput(
            row_id=row.row_id,
            slug=row.plot.slug,
            name=row.plot.name,
            network_path=row.network.path,
            network_name=row.network.name,
            run_id=str(row.network.run_id) if row.network.run_id else None,
            solved=row.available and row.network.solved,
            role=row.plot.role,
            fingerprint=fingerprint(row.definition) if row.definition else None,
            record_version=row.record_version,
        )
        for row in rows
    ]


def _history_before(messages: Sequence[Turn], turn: int) -> list[Turn]:
    """The messages the model had when writing assistant turn `turn`."""
    seen = 0
    history: list[Turn] = []
    for message in messages:
        if message.role == "assistant":
            seen += 1
            if seen == turn:
                break
        history.append(message)
    return history


async def _answers(
    decider: Decider | None,
    digest: str,
    candidates: Sequence[Any],
    mode: Mode,
    previous: Sequence[str],
) -> tuple[dict[str, DecisionAnswer] | None, bool]:
    if decider is None:
        return None, False
    answers: dict[str, DecisionAnswer] = {}
    try:
        for batch in build_questions(candidates, mode=mode, previous_fired=previous):
            answers.update((await decider(digest, batch)).answers)
    except Exception:  # noqa: BLE001 - counted, the replay goes on from the prior
        return None, True
    return answers, False


async def replay(
    spec: ReplaySpec,
    decider: Decider | None = None,
    constants: GateConstants = DEFAULT_CONSTANTS,
) -> ReplayResult:
    """Run the ranker over every assistant turn under the live condition."""
    result = ReplayResult(spec=spec, constants=constants)
    inputs = _inputs(spec.rows)
    by_id = {row.row_id: row for row in spec.rows}
    on_board: set[str] = set()
    board_lines: list[BoardLine] = []
    last_fired: int | None = None
    previous_titles: list[str] = []
    for turn in range(1, spec.turns + 1):
        mode: Mode = (
            "seed"
            if turn in spec.seed_turns
            else "event"
            if turn in spec.event_turns
            else "turn"
        )
        candidates = build_candidates(
            inputs,
            mode=mode,
            board_fingerprints=on_board,
            board_slugs_older=set(),
            topic=spec.topic,
            topic_plot_ids=spec.topic_plot_ids,
            stage=spec.stage,
            specs_text=None,
            networks=None if mode == "turn" else [r.network.path for r in spec.rows],
        )
        if not candidates:
            result.decisions.append({"turn": turn, "mode": mode, "skipped": "none"})
            continue
        digest = build_digest(
            DigestInputs(
                mode=mode,
                stage=spec.stage,
                candidates=candidates,
                board=board_lines,
                turns=_history_before(spec.messages, turn),
            )
        )
        answers, failed = await _answers(
            decider, digest, candidates, mode, previous_titles
        )
        result.provider_failures += int(failed)
        if answers is None and mode == "turn":
            # as live: a plain turn has no breakpoint, the prior alone stays silent
            why = "provider" if decider is not None else "no_provider"
            result.decisions.append({"turn": turn, "mode": mode, "skipped": why})
            continue
        scored = score(candidates, answers, constants)
        context = GateContext(
            mode=mode,
            stage=spec.stage,
            turn_index=turn - 1,
            turns_since_figure=None if last_fired is None else turn - last_fired,
            new_network=mode == "event",
        )
        outcome = gate(scored, context, constants, answers)
        fired = []
        for hit in outcome.fired:
            row = by_id[hit.row_id]
            if row.definition is not None:
                on_board.add(fingerprint(row.definition))
            board_lines.append(
                BoardLine(
                    title=f"{row.plot.name} — {row.network.name}",
                    network_name=row.network.name,
                    origin="seeded" if mode == "seed" else "ranked",
                    turn_added=turn,
                )
            )
            result.placements.append(Placement(turn, hit.row_id, hit.tier, hit.value))
            fired.append(hit.row_id)
        if fired:
            last_fired = turn
            previous_titles = [line.title for line in board_lines[-len(fired) :]]
        else:
            previous_titles = []
        result.decisions.append(
            {
                "turn": turn,
                "mode": mode,
                "cost": outcome.cost,
                "values": {s.candidate.row_id: round(s.value, 3) for s in scored},
                "fired": fired,
            }
        )
    return result


def score_replay(spec: ReplaySpec, placements: Sequence[Placement]) -> dict[str, float]:
    """The timing metrics of one replay.

    best_turn: labelled candidates that fired exactly at their ideal turn,
    over those with an ideal. recall: labelled candidates that fired inside
    their window at least once. too_early: placements before their window,
    over all placements. per_ten_turns: placements per ten assistant turns.
    silence_precision: turns at which no label was open where nothing fired,
    over such turns. never_violations: placements of never-candidates.
    """
    labelled = {k: v for k, v in spec.labels.items() if not v.never}
    first_by_row: dict[str, int] = {}
    for p in placements:
        first_by_row.setdefault(p.row_id, p.turn)
    with_ideal = [k for k, v in labelled.items() if v.ideal is not None]
    best = sum(1 for k in with_ideal if first_by_row.get(k) == labelled[k].ideal)
    recall = sum(
        1
        for k, v in labelled.items()
        if any(p.row_id == k and v.accepts(p.turn) for p in placements)
    )
    early = sum(
        1
        for p in placements
        if p.row_id in labelled and labelled[p.row_id].early(p.turn)
    )
    never = sum(1 for p in placements if p.row_id not in labelled)
    open_turns = {
        t for v in labelled.values() for t in range(1, spec.turns + 1) if v.accepts(t)
    }
    quiet_turns = [t for t in range(1, spec.turns + 1) if t not in open_turns]
    fired_turns = {p.turn for p in placements}
    silent = sum(1 for t in quiet_turns if t not in fired_turns)
    turns = max(spec.turns, 1)
    return {
        "best_turn": best / len(with_ideal) if with_ideal else float("nan"),
        "recall": recall / len(labelled) if labelled else float("nan"),
        "too_early": early / len(placements) if placements else 0.0,
        "per_ten_turns": 10.0 * len(placements) / turns,
        "silence_precision": silent / len(quiet_turns) if quiet_turns else float("nan"),
        "never_violations": float(never),
        "placements": float(len(placements)),
    }


async def fit(
    specs: Sequence[ReplaySpec],
    decider: Decider | None = None,
    grid: Mapping[str, Sequence[float]] | None = None,
    base: GateConstants = DEFAULT_CONSTANTS,
) -> list[tuple[dict[str, float], dict[str, float]]]:
    """Every grid point with its pooled metrics, best first: the highest
    recall among points under `TOO_EARLY_CAP`, then the lowest too-early."""
    grid = dict(grid or GRID)
    names = list(grid)
    results: list[tuple[dict[str, float], dict[str, float]]] = []
    for values in itertools.product(*(grid[n] for n in names)):
        point = dict(zip(names, values, strict=True))
        constants = dataclasses.replace(base, **cast("dict[str, Any]", point))
        placements: list[Placement] = []
        pooled: dict[str, list[float]] = {
            "best_turn": [],
            "recall": [],
            "too_early": [],
            "silence": [],
        }
        total_turns = 0
        for spec in specs:
            run = await replay(spec, decider, constants)
            m = run.metrics
            placements += run.placements
            total_turns += spec.turns
            for key, name in (
                ("best_turn", "best_turn"),
                ("recall", "recall"),
                ("too_early", "too_early"),
                ("silence", "silence_precision"),
            ):
                if m[name] == m[name]:  # not nan
                    pooled[key].append(m[name])
        mean = {k: (sum(v) / len(v) if v else float("nan")) for k, v in pooled.items()}
        metrics = {
            "best_turn": mean["best_turn"],
            "recall": mean["recall"],
            "too_early": mean["too_early"],
            "silence_precision": mean["silence"],
            "per_ten_turns": 10.0 * len(placements) / max(total_turns, 1),
        }
        results.append((point, metrics))

    def rank(
        entry: tuple[dict[str, float], dict[str, float]],
    ) -> tuple[int, float, float]:
        _, m = entry
        under = m["too_early"] <= TOO_EARLY_CAP
        recall = m["recall"] if m["recall"] == m["recall"] else -1.0
        return (0 if under else 1, -recall, m["too_early"])

    return sorted(results, key=rank)


def _label(value: Any) -> Label:
    if value in (None, "never", False):
        return Label()
    if isinstance(value, dict):
        window = value.get("window")
        return Label(
            ideal=value.get("ideal"),
            window=(int(window[0]), int(window[1])) if window else None,
        )
    msg = f"a label is 'never' or {{ideal, window}}, not {value!r}"
    raise ValueError(msg)


def _messages(source: Path) -> list[Turn]:
    """The conversation of a transcript file (`[{role, text}]`) or of a
    scenario's rows.json (its first session's text parts)."""
    data = json.loads(source.read_text())
    if isinstance(data, list):
        return [Turn(role=str(m["role"]), text=str(m.get("text", ""))) for m in data]
    sessions = data.get("sessions") or []
    if not sessions:
        return []
    turns: list[Turn] = []
    for message in sessions[0].get("messages", []):
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        parts = (message.get("parts") or {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if p.get("type") == "text")
        turns.append(Turn(role=role, text=text))
    return turns


def load_spec(labels_path: Path) -> ReplaySpec:
    """A `ReplaySpec` from a labels file:

    conversation: <transcript.json or rows.json, relative to the file>
    record: {dir: <record directory>, path: <network path>, name: <name>}
    stage: post-oracle
    topic: <topic card id>            # optional
    topic_plot_ids: [dispatch_weeks]  # optional
    moments: {seed: [1], event: [8]}  # optional
    candidates:
      "<network path>#<slug>": {ideal: 9, window: [8, 11]}
      "<network path>#<slug>": never
    """
    doc = yaml.safe_load(labels_path.read_text()) or {}
    base = labels_path.parent
    record = doc["record"]
    record_dir = (base / record["dir"]).resolve()
    rows = record_rows(record_dir, record["path"], record.get("name") or record["path"])
    moments = doc.get("moments") or {}
    return ReplaySpec(
        rows=rows,
        messages=_messages((base / doc["conversation"]).resolve()),
        labels={str(k): _label(v) for k, v in (doc.get("candidates") or {}).items()},
        seed_turns=frozenset(int(t) for t in moments.get("seed", [])),
        event_turns=frozenset(int(t) for t in moments.get("event", [])),
        stage=doc.get("stage", "post-oracle"),
        topic_plot_ids=list(doc.get("topic_plot_ids") or []),
        topic=doc.get("topic"),
        name=labels_path.stem,
    )
