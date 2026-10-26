"""The consultant's question card: `ask_user` puts one scoping question in
the chat as a typed card the client renders (lkslab/pypsa-app, the interview
widgets designed 2026-10-12) and ends the turn waiting for the answer.

The card is a `question` message part keyed by the tool call's id. The
user's answer comes back as their next message, carrying an `answer` part
that names the card (`services.agent.turn_open`), which the turn input
renders as their reply to that key (`services.agent.versions.answer_text`).
A typed reply works the same way: the client attaches the open card's id
with no values, so the card compacts and the text is the answer.

The tool shows while the study skill is in effect (`skills/study/SKILL.md`
names the `question` toolset) and halts the turn once called: the halt
notice (`fragments/halt-question.md`) tells the model to end its reply
without repeating the question, and a second card in the same turn is
refused.
"""

from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.schemas.agent import (
    NumberField,
    QuestionKind,
    QuestionOption,
    QuestionPart,
    QuestionPreset,
)
from pypsa_app.backend.services.agent.turn_sink import NewPart

question_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

# The scoping interview's keys in the order `fragments/stage-scoping.md`
# asks them: a card's eyebrow reads "<position> / <total> · <key>".
INTERVIEW_KEYS: tuple[str, ...] = (
    "question",
    "model",
    "countries",
    "sectors",
    "carriers",
    "topic_card",
    "planning_horizons",
    "foresight",
    "spatial_resolution",
    "temporal_resolution",
    "emissions_target",
    "extraction",
    "scenarios",
    "policy",
)

MIN_CHOICES = 2
MAX_OPTIONS = 12


def position_of(key: str) -> int | None:
    """The key's 1-based place in the interview, None outside it."""
    return INTERVIEW_KEYS.index(key) + 1 if key in INTERVIEW_KEYS else None


def check_card(
    *,
    kind: QuestionKind,
    options: list[QuestionOption],
    presets: list[QuestionPreset],
    fields: list[NumberField],
) -> None:
    """Refuse a card the client could not draw as asked."""
    values = [o.value for o in options]
    if len(set(values)) != len(values):
        msg = "every option needs its own value"
        raise ModelRetry(msg)
    if len(options) > MAX_OPTIONS:
        msg = f"at most {MAX_OPTIONS} options on one card"
        raise ModelRetry(msg)
    defaults = sum(o.default for o in options)
    if kind in ("single", "multi") and len(options) < MIN_CHOICES:
        msg = f"a {kind} card needs at least {MIN_CHOICES} options"
        raise ModelRetry(msg)
    if kind == "single" and defaults > 1:
        msg = "a single card marks at most one option as the default"
        raise ModelRetry(msg)
    if kind == "confirm" and len(options) not in (0, MIN_CHOICES):
        msg = "a confirm card takes no options, or exactly two: yes, then the objection"
        raise ModelRetry(msg)
    if kind != "number" and (presets or fields):
        msg = "presets and fields belong to a number card"
        raise ModelRetry(msg)
    if kind == "number" and presets and fields:
        msg = (
            "a number card takes presets (one value) or fields (one per horizon),"
            " not both"
        )
        raise ModelRetry(msg)
    names = [f.name for f in fields]
    if len(set(names)) != len(names):
        msg = "every field needs its own name"
        raise ModelRetry(msg)
    if sum(p.tag == "default" for p in presets) > 1:
        msg = "a number card marks at most one preset as the default"
        raise ModelRetry(msg)


@effects.tool(question_toolset, touches=frozenset())
async def ask_user(  # noqa: PLR0913 the card's whole shape, keyword-only
    ctx: RunContext[TurnDeps],
    key: str,
    question: str,
    kind: QuestionKind = "single",
    *,
    options: list[QuestionOption] | None = None,
    presets: list[QuestionPreset] | None = None,
    fields: list[NumberField] | None = None,
    unit: str | None = None,
    hint: str | None = None,
) -> dict[str, Any]:
    """Ask the user one scoping question as a card in the chat, and end the
    turn waiting for the answer.

    One card per turn, on the one specs key being settled: frame it in a
    sentence of prose first, call this, then end your reply without
    repeating the question or its options. The answer arrives as the user's
    next message ("Answer to the <key> question: <values>", or their own
    words) and settles the key. The user can always type instead of
    clicking, so the card is a way to answer, never the only one.

    Args:
        key: The specs key the question settles (`sectors`,
            `temporal_resolution`, ...), which the card's eyebrow names; a
            topic's own question keeps the key the brief gives it, shown
            without a place in the fourteen.
        question: The question in one line, as the card's title.
        kind: `single` for one answer among options; `multi` for a set of
            them, sent together; `number` for a count or a per-horizon value,
            with presets or fields; `confirm` for a yes or an objection
            (no options, or exactly two); `open` for a key answered in the
            user's words, the options being two or three readings offered
            as chips.
        options: The choices: `value` is what the key takes, `label` the
            row's text, `detail` one line on what the choice costs or
            means (the brief's trade-off, where one bears on it),
            `default` true on the option the model ships with.
        presets: A number card's preset chips, each a value tagged
            `default`, `floor` or neither.
        fields: A number card asked per horizon: one row per study year,
            `name` the year, `default` the shipped value shown beside it.
            The answer comes back as `<name>=<number>` per row.
        unit: A number card's unit, shown after the input (`nodes`, `%`).
        hint: One line for the card's footer, in place of the default one.
    """
    deps = ctx.deps
    if deps.asked is not None:
        return {"error": f"one card per turn: the {deps.asked} card is already waiting"}
    if not key.strip() or not question.strip():
        msg = "key and question must not be blank"
        raise ModelRetry(msg)
    opts = options or []
    chips = presets or []
    flds = fields or []
    check_card(kind=kind, options=opts, presets=chips, fields=flds)
    part = QuestionPart(
        type="question",
        id=ctx.tool_call_id or f"question-{key}",
        key=key.strip(),
        position=position_of(key.strip()),
        total=len(INTERVIEW_KEYS),
        question=question.strip(),
        kind=kind,
        options=opts,
        presets=chips,
        fields=flds,
        unit=unit,
        hint=hint,
    )
    deps.asked = part.key
    halt_turn(deps, f"the {part.key} card is waiting for the user's answer")
    await deps.events.put(NewPart(part))
    return {
        "asked": part.key,
        "question_id": part.id,
        "status": (
            "the card is on screen; close your reply with one short line at most,"
            " never its options"
        ),
    }
