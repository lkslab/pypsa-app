"""Layer 1's questions: what the decision model is asked about the figure
candidates, and the five levels an answer lands on. Pure.

One request per decision carries, over the digest as its state: `pick` (a
`choice` over the candidate aliases `f1..fN` and `none`, the model's own
wait vote), one `s{i}` `score` per candidate on the five anchored levels of
`SCALE`, and in turn and event mode the dialogue questions `act` (what the
user is doing), `asks` (should the reply end on a question) and, when the
previous decision fired, `mention` (does the user refer to it). Seed mode
has no conversation, so it drops the dialogue questions and asks `pick`
about introducing the network. Batches hold at most `BATCH` questions; with
`candidates.MAX_CANDIDATES` rows one batch is enough. The answers are read
by `gate.score` and `gate.cost`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pypsa_app.backend.schemas.decision import (
    ChoiceQuestion,
    NoulQuestion,
    ScoreQuestion,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pypsa_app.backend.schemas.decision import DecisionQuestion
    from pypsa_app.backend.services.agent.figures.candidates import Candidate
    from pypsa_app.backend.services.agent.figures.gate import Mode

# Questions per request, the decision endpoint's comfortable batch (as the
# sector annotation uses).
BATCH: Final = 40

# The five levels a figure can land on, lowest first; each scale entry
# carries its anchor so the model reads the rubric in the criteria.
LEVEL_ANCHORS: Final[tuple[tuple[str, str], ...]] = (
    (
        "distracting",
        "showing it now would pull the user away from what they are doing",
    ),
    ("unrelated", "it has nothing to do with the question on the table"),
    ("nice to have", "related, but nothing the user needs for this exchange"),
    ("supports", "it directly supports the question on the table"),
    ("asked", "the user is in effect asking for it"),
)
LEVEL_NAMES: Final[tuple[str, ...]] = tuple(name for name, _ in LEVEL_ANCHORS)
SCALE: Final[tuple[str, ...]] = tuple(
    f"{name}: {anchor}" for name, anchor in LEVEL_ANCHORS
)
_LEVEL_INDEX: Final[dict[str, int]] = {
    **{entry: i for i, entry in enumerate(SCALE)},
    **{name: i for i, name in enumerate(LEVEL_NAMES)},
}

# What the user is doing in their latest message, each option explained.
DIALOGUE_ACT_ANCHORS: Final[tuple[tuple[str, str], ...]] = (
    ("answering", "replying to something the assistant asked"),
    ("asking", "putting a question or a request to the assistant"),
    ("exploring", "looking around, thinking aloud, open to input"),
    ("deciding", "weighing options and about to settle one"),
    ("confused", "lost, or correcting a misunderstanding"),
    ("off_topic", "talking about something other than the study"),
)
DIALOGUE_ACTS: Final[tuple[str, ...]] = tuple(name for name, _ in DIALOGUE_ACT_ANCHORS)

NONE: Final = "none"

_PICK_TURN = (
    "Which single figure, if any, would the user most want to see beside the "
    "next reply? The candidates are listed in the state by alias with what "
    "they draw on (a network, or the study's planned run or run) and the "
    "question they answer. Choose `none` when no figure belongs beside this "
    "reply, or when it is better to wait."
)
_PICK_SEED = (
    "The user is about to open this network for the first time and nothing "
    "has been said about it yet. Which single figure would best introduce it? "
    "The candidates are listed in the state by alias with the question each "
    "answers. Choose `none` when none of them should be shown unasked."
)
_SCORE_TURN = (
    "How would figure {alias} ({name}, {network}) land if it appeared beside "
    "the next reply?"
)
_SCORE_SEED = (
    "How would figure {alias} ({name}, {network}) land if it were waiting on "
    "the network's Results board when the user first opens it?"
)
_ACT = "What is the user doing in their latest message? " + "; ".join(
    f"`{name}`: {anchor}" for name, anchor in DIALOGUE_ACT_ANCHORS
)
_ASKS = (
    "Should the assistant's reply end by asking the user something they have "
    "not settled yet (a choice the study still needs from them)?"
)
_MENTION = (
    "Does the user's latest message refer to a figure attached to the previous "
    "reply ({titles})?"
)
# The question about a field a candidate's plot leaves to the model.
_PARAM = (
    "If figure {alias} ({name}, {scope}) goes up, which {field} should it show? "
    "{meanings}. Pick the one closest to what the user is working on now."
)


def level_index(key: str) -> int:
    """The index of a scale entry (or its bare name) in `SCALE`."""
    try:
        return _LEVEL_INDEX[key]
    except KeyError:
        msg = f"not a level: {key!r}"
        raise ValueError(msg) from None


def pick_question(candidates: Sequence[Candidate], mode: Mode) -> ChoiceQuestion:
    options = [*(c.alias for c in candidates), NONE]
    return ChoiceQuestion(
        type="choice",
        instructions=_PICK_SEED if mode == "seed" else _PICK_TURN,
        options=options,
    )


def score_question(candidate: Candidate, mode: Mode) -> ScoreQuestion:
    template = _SCORE_SEED if mode == "seed" else _SCORE_TURN
    return ScoreQuestion(
        type="score",
        instructions=template.format(
            alias=candidate.alias,
            name=candidate.name,
            network=candidate.scope_name,
        ),
        scale=list(SCALE),
    )


def dialogue_questions(previous_fired: Sequence[str]) -> dict[str, DecisionQuestion]:
    """`act` and `asks`, plus `mention` when the previous decision fired the
    figures named in `previous_fired` (their titles)."""
    questions: dict[str, DecisionQuestion] = {
        "act": ChoiceQuestion(
            type="choice", instructions=_ACT, options=list(DIALOGUE_ACTS)
        ),
        "asks": NoulQuestion(type="noul", instructions=_ASKS),
    }
    if previous_fired:
        questions["mention"] = NoulQuestion(
            type="noul",
            instructions=_MENTION.format(titles="; ".join(previous_fired)),
        )
    return questions


def param_question(
    candidate: Candidate, name: str, options: Mapping[str, str]
) -> ChoiceQuestion:
    """Which value of its field `name` candidate's plot should show, each
    value with what it means (a choice's options cannot carry that)."""
    meanings = "; ".join(f"{value}: {meaning}" for value, meaning in options.items())
    return ChoiceQuestion(
        type="choice",
        instructions=_PARAM.format(
            alias=candidate.alias,
            name=candidate.name,
            scope=candidate.scope_name,
            field=name,
            meanings=meanings,
        ),
        options=list(options),
    )


def build_questions(
    candidates: Sequence[Candidate],
    *,
    mode: Mode,
    previous_fired: Sequence[str] = (),
    choices: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None,
) -> list[dict[str, DecisionQuestion]]:
    """The requests' question sets, each at most `BATCH` long.

    The first batch carries `pick` over every candidate and, outside seed
    mode, the dialogue questions and one question per field a candidate's
    plot leaves to the model (`choices`, keyed `<alias>_<field>`); the scores
    fill it up and spill into further batches. No candidates, no questions.
    """
    if not candidates:
        return []
    head: dict[str, DecisionQuestion] = {"pick": pick_question(candidates, mode)}
    if mode != "seed":
        head.update(dialogue_questions(previous_fired))
        by_alias = {c.alias: c for c in candidates}
        for alias, fields in (choices or {}).items():
            candidate = by_alias.get(alias)
            if candidate is None:
                continue
            for name, options in fields.items():
                head[f"{alias}_{name}"] = param_question(candidate, name, options)
    batches: list[dict[str, DecisionQuestion]] = [head]
    for candidate in candidates:
        if len(batches[-1]) >= BATCH:
            batches.append({})
        batches[-1][f"s{candidate.alias[1:]}"] = score_question(candidate, mode)
    return batches


__all__ = [
    "BATCH",
    "DIALOGUE_ACTS",
    "DIALOGUE_ACT_ANCHORS",
    "LEVEL_ANCHORS",
    "LEVEL_NAMES",
    "NONE",
    "SCALE",
    "build_questions",
    "dialogue_questions",
    "level_index",
    "param_question",
    "pick_question",
    "score_question",
]
