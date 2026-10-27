"""Layer 2: the expected-utility gate over scored figure candidates. Pure.

`score` turns the decision model's answers (or, without any, the layer-0
prior) into one value per candidate; `gate` compares those values with the
cost of interrupting now and says which candidates fire and at which tier
(`ref`: a chart-ref card in the reply; `board`: the network tab's Results
board only). Every term has a named constant in `GateConstants`, hand-set at
first and fitted on replayed labels later; `GateOutcome.terms` carries the
numbers for the decision log so a decision can be replayed.

    value(c) = E[level]/4 · (1 - P(none)) · novelty · stage_fit · (1 - inputs_open/2)
    cost     = base(stage, mode) + early + interrupt(act) + reply_asks·P(asks)
               + fatigue - breakpoint
               (an event charges neither interrupt nor reply_asks)
    fatigue  = f0 · (1 + ignored) · exp(-turns_since_figure / tau)
    fire k   : value_k - cost - k·delta > margin(H_k), k ≤ K(mode)
    tier     : ref when value - cost > tau_ref, else board

Hard rules: nothing fires when the reply already carries a `show_plots`
result; seed decisions are board-only (there is no reply to carry a card);
at most one ref per turn unless the user asked for figures. Duplicates of a
board entry never get this far (`candidates` drops them).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal

from pypsa_app.backend.schemas.decision import (
    ChoiceAnswer,
    NoulAnswer,
    ScoreAnswer,
)
from pypsa_app.backend.services.agent.figures.questions import (
    DIALOGUE_ACTS,
    SCALE,
    level_index,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pypsa_app.backend.schemas.decision import DecisionAnswer
    from pypsa_app.backend.schemas.turn import Stage
    from pypsa_app.backend.services.agent.figures.candidates import Candidate

Mode = Literal["seed", "event", "turn"]
Tier = Literal["ref", "board"]

# The highest level's index: E[level] runs 0..TOP_LEVEL and is divided by it.
TOP_LEVEL: Final = len(SCALE) - 1
# The entropy of a uniform distribution over the levels, the margin's scale.
_MAX_ENTROPY: Final = math.log(len(SCALE))


@dataclass(frozen=True)
class GateConstants:
    """Every number the gate uses, with why it starts where it does.

    The terms sit on the scale of the values the decision model gives (a
    turn's best plot scores 0.1-0.35, an event's up to 0.5; refitted on the
    z3 sessions of 2026-10-27, where a turn's bar of ~0.9 let nothing fire).
    `base` is the cost of showing anything at all, small on every stage: the
    value carries the stage (`stage_fit`), and an interview should add a plot
    whenever one clearly bears on the answer. Seed and event moments are
    breakpoints (Iqbal & Bailey), so `breakpoint` takes their base away
    again. The first turns of a session add `early_extra`: nothing is settled
    yet. `interrupt` follows the dialogue act: a user who is confused or
    deciding is mid-thought; one exploring welcomes a prompt. Answering costs
    nothing extra: a card interview's every turn is an answer, and a plot of
    what the answer is about helps it. `reply_asks` weights the model's
    probability that the reply ends on a question, where a figure competes
    with it; light, since an interview reply nearly always asks. Neither
    applies to an event: the event is the break, and the act reads the
    user's last message, which by then is stale. `fatigue` decays over the
    turns since the last figure and grows with every figure the user
    ignored; it keeps the turns after a figure quiet, so the interview adds
    plots one at a time. The k-th figure costs `delta` more than the
    (k-1)-th, bounding a seed board; an event fires at most `k_event` (the
    opening of an interview shows one or two, not a board). `margin` grows
    with the entropy of the level distribution: an unsure score needs a
    larger lead. `tau_ref` starts conservative: only a clear lead reaches the
    chat as a card. `none_floor` stands in for P(none) when no provider
    answered (layer 0).
    """

    base_turn: Mapping[str, float] = field(
        default_factory=lambda: {
            "scoping": 0.05,
            "pre-bundle": 0.05,
            "post-oracle": 0.05,
        }
    )
    base_seed: float = 0.25
    base_event: float = 0.20
    early_turns: int = 3
    early_extra: float = 0.10
    interrupt: Mapping[str, float] = field(
        default_factory=lambda: {
            "answering": 0.0,
            "confused": 0.25,
            "deciding": 0.10,
            "asking": 0.0,
            "exploring": -0.05,
            "off_topic": 0.10,
        }
    )
    reply_asks: float = 0.05
    f0: float = 0.15
    tau: float = 3.0
    breakpoint_seed: float = 0.45
    breakpoint_event: float = 0.45
    new_network_bonus: float = 0.20
    delta_seed: float = 0.12
    delta_event: float = 0.15
    delta_turn: float = 0.05
    margin_floor: float = 0.05
    margin_slope: float = 0.10
    tau_ref: float = 0.25
    k_seed: int = 6
    k_event: int = 2
    k_turn: int = 2
    none_floor: float = 0.15

    def base(self, stage: Stage, mode: Mode) -> float:
        if mode == "seed":
            return self.base_seed
        if mode == "event":
            return self.base_event
        return self.base_turn[stage]

    def breakpoint(self, mode: Mode) -> float:
        if mode == "seed":
            return self.breakpoint_seed
        if mode == "event":
            return self.breakpoint_event
        return 0.0

    def delta(self, mode: Mode) -> float:
        if mode == "seed":
            return self.delta_seed
        if mode == "event":
            return self.delta_event
        return self.delta_turn

    def k(self, mode: Mode) -> int:
        if mode == "seed":
            return self.k_seed
        if mode == "event":
            return self.k_event
        return self.k_turn


DEFAULT_CONSTANTS: Final = GateConstants()


@dataclass(frozen=True)
class GateContext:
    """What the gate knows about the moment, beyond the candidates."""

    mode: Mode
    stage: Stage
    turn_index: int = 0
    """Answered turns so far in the session; the first turns cost extra."""
    turns_since_figure: int | None = None
    """Turns since a figure last fired in this session, None when none did."""
    ignored: int = 0
    """Figures fired earlier in the session that got no outcome."""
    new_network: bool = False
    """An event turn whose run produced a network the project did not have."""
    user_asked: bool = False
    """The user asked for figures this turn: more than one ref may fire."""
    reply_has_show_plots: bool = False
    """The reply already carries a `show_plots` result: nothing fires."""


@dataclass(frozen=True)
class Scored:
    """One candidate with its layer-1 reading and the resulting value."""

    candidate: Candidate
    expected: float
    """E[level] in 0..TOP_LEVEL."""
    entropy: float
    """The level distribution's entropy in nats, 0 for a one-hot answer."""
    p_none: float
    value: float


@dataclass(frozen=True)
class Fired:
    """One candidate the gate let through."""

    row_id: str
    alias: str
    tier: Tier
    value: float


@dataclass(frozen=True)
class GateOutcome:
    fired: tuple[Fired, ...]
    cost: float
    terms: Mapping[str, float]
    """Every cost term by name, for the decision log."""
    skipped: str | None = None
    """Why nothing could fire, when a hard rule stopped the gate."""


def _normalised(probabilities: Mapping[str, float]) -> dict[str, float]:
    total = sum(max(p, 0.0) for p in probabilities.values())
    if total <= 0:
        return {}
    return {k: max(p, 0.0) / total for k, p in probabilities.items()}


def expected_level(answer: ScoreAnswer) -> tuple[float, float]:
    """The expected level index (0..TOP_LEVEL) and the entropy in nats of a
    score answer over `SCALE`. Probabilities are renormalised; an answer
    without any is one-hot on its position."""
    probabilities = _normalised(answer.probabilities)
    if not probabilities:
        probabilities = {answer.position: 1.0}
    expected = 0.0
    entropy = 0.0
    for key, p in probabilities.items():
        expected += level_index(key) * p
        if p > 0:
            entropy -= p * math.log(p)
    return expected, entropy


def _p_none(answer: DecisionAnswer | None) -> float | None:
    if not isinstance(answer, ChoiceAnswer):
        return None
    probabilities = _normalised(answer.probabilities)
    if not probabilities:
        return 1.0 if answer.choice == "none" else 0.0
    return probabilities.get("none", 0.0)


def _p_yes(answer: DecisionAnswer | None) -> float:
    return answer.p_yes if isinstance(answer, NoulAnswer) else 0.0


def _act(answer: DecisionAnswer | None) -> str | None:
    if isinstance(answer, ChoiceAnswer) and answer.choice in DIALOGUE_ACTS:
        return answer.choice
    return None


def _value(candidate: Candidate, relevance: float, p_none: float) -> float:
    return (
        relevance
        * (1.0 - p_none)
        * candidate.novelty
        * candidate.stage_fit
        * (1.0 - 0.5 * candidate.inputs_open)
    )


def score(
    candidates: Sequence[Candidate],
    answers: Mapping[str, DecisionAnswer] | None,
    constants: GateConstants = DEFAULT_CONSTANTS,
) -> list[Scored]:
    """Every candidate with its value, in the candidates' order.

    With answers, a candidate's relevance is its `s{i}` score's expected
    level over the top level and P(none) the `pick` answer's; a candidate
    whose score is missing, or every candidate when `answers` is None (layer
    0), reads its prior as the relevance and `none_floor` as P(none).
    """
    answered = answers or {}
    p_none = _p_none(answered.get("pick"))
    scored: list[Scored] = []
    for candidate in candidates:
        answer = answered.get(f"s{candidate.alias[1:]}")
        if isinstance(answer, ScoreAnswer):
            expected, entropy = expected_level(answer)
            relevance = expected / TOP_LEVEL
            none = constants.none_floor if p_none is None else p_none
        else:
            relevance = candidate.prior
            expected, entropy = relevance * TOP_LEVEL, 0.0
            none = constants.none_floor
        scored.append(
            Scored(
                candidate,
                expected=expected,
                entropy=entropy,
                p_none=none,
                value=_value(candidate, relevance, none),
            )
        )
    return scored


def margin(entropy: float, constants: GateConstants = DEFAULT_CONSTANTS) -> float:
    """The lead a candidate's value needs over the cost: wider level
    distributions need more."""
    return constants.margin_floor + constants.margin_slope * entropy / _MAX_ENTROPY


def fatigue(ctx: GateContext, constants: GateConstants = DEFAULT_CONSTANTS) -> float:
    """Zero before any figure fired, then decaying from `f0` per ignored
    figure over the turns since the last one."""
    if ctx.turns_since_figure is None:
        return 0.0
    return (
        constants.f0
        * (1 + ctx.ignored)
        * math.exp(-ctx.turns_since_figure / constants.tau)
    )


def cost(
    ctx: GateContext,
    answers: Mapping[str, DecisionAnswer] | None,
    constants: GateConstants = DEFAULT_CONSTANTS,
) -> tuple[float, dict[str, float]]:
    """The cost of interrupting now and its terms by name."""
    act = _act((answers or {}).get("act")) if ctx.mode != "event" else None
    asks = _p_yes((answers or {}).get("asks")) if ctx.mode != "event" else 0.0
    terms = {
        "base": constants.base(ctx.stage, ctx.mode),
        "early": (
            constants.early_extra
            if ctx.mode == "turn" and ctx.turn_index < constants.early_turns
            else 0.0
        ),
        "interrupt": constants.interrupt.get(act, 0.0) if act else 0.0,
        "reply_asks": constants.reply_asks * asks,
        "fatigue": fatigue(ctx, constants),
        "breakpoint": -constants.breakpoint(ctx.mode),
        "new_network": (
            -constants.new_network_bonus
            if ctx.mode == "event" and ctx.new_network
            else 0.0
        ),
    }
    return sum(terms.values()), terms


def gate(
    scored: Sequence[Scored],
    ctx: GateContext,
    constants: GateConstants = DEFAULT_CONSTANTS,
    answers: Mapping[str, DecisionAnswer] | None = None,
) -> GateOutcome:
    """Which scored candidates fire now, by value, and at which tier.

    `answers` are the same the candidates were scored with; the gate reads
    the dialogue act and the reply-asks probability from them.
    """
    total, terms = cost(ctx, answers, constants)
    if ctx.reply_has_show_plots:
        return GateOutcome((), total, terms, skipped="show_plots")
    ranked = sorted(scored, key=lambda s: (-s.value, s.candidate.alias))
    fired: list[Fired] = []
    refs = 0
    for k, entry in enumerate(ranked[: constants.k(ctx.mode)], start=1):
        lead = entry.value - total - k * constants.delta(ctx.mode)
        if lead <= margin(entry.entropy, constants):
            break
        tier: Tier = "board"
        if (
            ctx.mode != "seed"
            and entry.value - total > constants.tau_ref
            and (refs == 0 or ctx.user_asked)
        ):
            tier = "ref"
            refs += 1
        fired.append(
            Fired(entry.candidate.row_id, entry.candidate.alias, tier, entry.value)
        )
    return GateOutcome(tuple(fired), total, terms)


__all__ = [
    "DEFAULT_CONSTANTS",
    "TOP_LEVEL",
    "Fired",
    "GateConstants",
    "GateContext",
    "GateOutcome",
    "Mode",
    "Scored",
    "Tier",
    "cost",
    "expected_level",
    "fatigue",
    "gate",
    "margin",
    "score",
]
