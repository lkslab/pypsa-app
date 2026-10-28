"""The interview's question cards: `ask_user`, its part, the batch of up to
five a turn puts up and the tools it closes, the answers' round trip through
the turn opener, and the fake LLM's directive."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError
from pydantic_ai import ModelRetry

from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import tools_open
from pypsa_app.backend.agent.prompt import monitor_notice
from pypsa_app.backend.agent.question_tools import (
    INTERVIEW_KEYS,
    ask_user,
    position_of,
)
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from pypsa_app.backend.schemas.agent import (
    MAX_CARDS,
    AgentMessageCreate,
    AgentMessageParts,
    AnswerCreate,
    NumberField,
    QuestionOption,
    QuestionPart,
    QuestionPreset,
)
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent.errors import NoOpenQuestionError
from pypsa_app.backend.services.agent.turn_input import build_turn_input
from pypsa_app.backend.services.agent.turn_open import (
    open_interactive_turn,
    open_questions,
)
from pypsa_app.backend.services.agent.turn_sink import NewPart, place
from pypsa_app.backend.services.agent.versions import (
    answer_text,
    answers_text,
    prompt_text,
)
from tests.helpers.agent import bare_deps, tool_names
from tests.helpers.agent_llm import stub_models_fetch
from tests.helpers.fakellm import parse_directive, parse_directives

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps

SECTORS = [
    QuestionOption(
        value="all", label="All sectors coupled", detail="The default.", default=True
    ),
    QuestionOption(value="electricity", label="Electricity only"),
]


class _Ctx:
    """The slice of RunContext the tool reads."""

    def __init__(self, deps: TurnDeps, call_id: str = "call-1") -> None:
        self.deps = deps
        self.tool_call_id = call_id


# --- the tool ------------------------------------------------------------------


async def test_the_card_shows_with_the_study_skill_and_not_in_bobs_turn() -> None:
    deps = bare_deps(
        project=ProjectDirInfo(project_id=str(uuid.uuid4()), workdir="/nonexistent")
    )
    assert "ask_user" not in await tool_names(deps, skills=())
    assert "ask_user" in await tool_names(deps, skills={"study"})


async def test_ask_user_emits_the_part_closes_the_tools_and_names_the_key() -> None:
    deps = bare_deps()

    result = await ask_user(
        _Ctx(deps, "c7"), "sectors", "Which sectors?", "single", options=SECTORS
    )

    assert result["asked"] == "sectors"
    assert result["question_id"] == "c7"
    assert deps.asked == ["sectors"]
    # One card closes the other tools but is no halt: the batch may grow.
    assert deps.halt is None
    assert not tools_open(deps)
    event = deps.events.get_nowait()
    assert isinstance(event, NewPart)
    part = event.part
    assert isinstance(part, QuestionPart)
    assert (part.id, part.key, part.position, part.total) == ("c7", "sectors", 4, 14)
    assert part.kind == "single"
    assert [o.value for o in part.options] == ["all", "electricity"]
    assert part.options[0].default
    # The halt notice names the card, not a monitor.
    assert "Cards on screen, your questions: sectors." in monitor_notice(deps)
    assert "never restate a question" in monitor_notice(deps)


async def test_a_topics_own_card_keeps_its_key_without_a_place() -> None:
    deps = bare_deps()

    await ask_user(
        _Ctx(deps, "c9"),
        "industry_heat",
        "How is process heat treated?",
        "single",
        options=SECTORS,
    )

    event = deps.events.get_nowait()
    assert isinstance(event, NewPart)
    part = event.part
    assert isinstance(part, QuestionPart)
    assert (part.key, part.position, part.total) == ("industry_heat", None, 14)


async def test_the_carbon_price_value_card_sits_under_the_emissions_place() -> None:
    """A price settles carbon_price in item 11's place: it is no fifteenth key."""
    deps = bare_deps()

    await ask_user(
        _Ctx(deps, "c10"),
        "carbon_price",
        "Which CO2 price per horizon?",
        "number",
        fields=[NumberField(name="2040", label="2040")],
        unit="EUR/tCO2",
    )

    event = deps.events.get_nowait()
    assert isinstance(event, NewPart)
    part = event.part
    assert isinstance(part, QuestionPart)
    assert (part.key, part.position, part.total) == ("carbon_price", None, 14)


async def test_a_turn_puts_up_a_batch_of_five_cards_then_halts() -> None:
    deps = bare_deps(
        project=ProjectDirInfo(project_id=str(uuid.uuid4()), workdir="/nonexistent")
    )
    before = await tool_names(deps, skills={"study"})
    assert {"ask_user", "write_artifact"} <= before

    await ask_user(_Ctx(deps, "c1"), "sectors", "Which?", "single", options=SECTORS)
    # After a card only the card tool shows, for the batch's remaining cards.
    assert await tool_names(deps, skills={"study"}) == {"ask_user"}
    for i, key in enumerate(("carriers", "industry_heat", "foresight"), start=2):
        await ask_user(_Ctx(deps, f"c{i}"), key, "Which?", "open")
        assert deps.halt is None
    await ask_user(_Ctx(deps, "c5"), "extraction", "Which?", "open")

    assert deps.asked == [
        "sectors",
        "carriers",
        "industry_heat",
        "foresight",
        "extraction",
    ]
    assert deps.halt is not None
    assert await tool_names(deps, skills={"study"}) == set()
    assert deps.events.qsize() == MAX_CARDS
    notice = monitor_notice(deps)
    assert (
        "Cards on screen, your questions: sectors, carriers, industry_heat,"
        " foresight and extraction."
    ) in notice
    with pytest.raises(ModelRetry, match="at most 5 cards"):
        await ask_user(_Ctx(deps, "c6"), "scenarios", "Which?", "open")
    assert deps.events.qsize() == MAX_CARDS


async def test_a_key_asked_twice_in_one_turn_is_a_retry() -> None:
    deps = bare_deps()
    await ask_user(_Ctx(deps), "sectors", "Which?", "single", options=SECTORS)

    with pytest.raises(ModelRetry, match="already on screen"):
        await ask_user(_Ctx(deps, "c2"), "sectors", "Which again?", "open")
    assert deps.asked == ["sectors"]
    assert deps.events.qsize() == 1


@pytest.mark.parametrize(
    ("kind", "kwargs", "reason"),
    [
        ("single", {"options": SECTORS[:1]}, "at least 2 options"),
        (
            "single",
            {"options": [SECTORS[0], QuestionOption(value="all", label="Again")]},
            "its own value",
        ),
        ("open", {"presets": [QuestionPreset(value=50)]}, "belong to a number card"),
        ("confirm", {"options": SECTORS[:1]}, "exactly two"),
    ],
)
async def test_a_card_the_client_cannot_draw_is_a_retry(
    kind: str, kwargs: dict[str, Any], reason: str
) -> None:
    deps = bare_deps()
    with pytest.raises(ModelRetry, match=reason):
        await ask_user(_Ctx(deps), "sectors", "Which?", kind, **kwargs)  # type: ignore[arg-type]
    assert deps.asked == []
    assert deps.events.empty()


async def test_a_number_card_carries_presets_unit_and_fields() -> None:
    deps = bare_deps()
    await ask_user(
        _Ctx(deps),
        "spatial_resolution",
        "How many nodes?",
        "number",
        presets=[QuestionPreset(value=40, tag="floor"), QuestionPreset(value=50)],
        unit="nodes",
    )
    event = deps.events.get_nowait()
    assert isinstance(event, NewPart)
    part = event.part
    assert isinstance(part, QuestionPart)
    assert part.unit == "nodes"
    assert [p.tag for p in part.presets] == ["floor", None]
    assert part.position == 9


def test_a_key_outside_the_interview_has_no_position() -> None:
    assert position_of("assumptions") is None
    assert position_of("question") == 1
    assert position_of("policy") == len(INTERVIEW_KEYS) == 14


def test_the_interview_keys_follow_the_scoping_text() -> None:
    """The eyebrow's numbering is the stage text's."""
    text = TREE.render("stage-scoping")
    numbered = re.findall(r"^(\d+)\. ([a-z_]+):", text, flags=re.MULTILINE)
    assert [key for _, key in numbered] == list(INTERVIEW_KEYS)
    assert [int(n) for n, _ in numbered] == list(range(1, 15))


def test_a_question_part_replaces_its_twin_by_id() -> None:
    first = QuestionPart(
        type="question",
        id="c1",
        key="sectors",
        position=4,
        total=14,
        question="Which?",
        kind="single",
        options=SECTORS,
    )
    again = first.model_copy(update={"question": "Which sectors?"})
    other = first.model_copy(update={"id": "c2"})
    assert place([first], again) == 0
    assert place([first], other) == 1


# --- the schemas ---------------------------------------------------------------


def test_question_and_answer_parts_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {
                "type": "question",
                "id": "c1",
                "key": "sectors",
                "position": 4,
                "total": 14,
                "question": "Which sectors?",
                "kind": "multi",
                "options": [{"value": "heat", "label": "Heat"}],
            },
            {
                "type": "answer",
                "question_id": "c1",
                "key": "sectors",
                "values": ["heat"],
            },
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    question, answer = parsed.parts
    assert question.type == "question"
    assert question.kind == "multi"
    assert question.options[0].detail == ""
    assert not question.options[0].default
    assert question.presets == []
    assert question.fields == []
    assert answer.type == "answer"
    assert answer.values == ["heat"]
    assert AgentMessageParts.model_validate(parsed.model_dump(mode="json")) == parsed


def test_a_message_may_be_blank_only_with_a_chosen_answer() -> None:
    body = AgentMessageCreate(
        content="",
        answers=[
            AnswerCreate(question_id="c1", values=["heat"]),
            AnswerCreate(question_id="c2"),
        ],
    )
    assert len(body.answers) == 2
    with pytest.raises(ValidationError):
        AgentMessageCreate(content="  ")
    with pytest.raises(ValidationError):
        AgentMessageCreate(content="", answers=[AnswerCreate(question_id="c1")])
    with pytest.raises(ValidationError):
        AgentMessageCreate(
            content="x",
            answers=[AnswerCreate(question_id=f"c{i}") for i in range(MAX_CARDS + 1)],
        )


def test_answer_text_reads_as_the_users_reply_to_the_key() -> None:
    part = {"key": "sectors", "values": ["heat", "industry"]}
    assert answer_text(part, "") == "Answer to the sectors question: heat, industry"
    assert answer_text({"key": "sectors", "values": []}, "Heat plus industry") == (
        "Answer to the sectors question, in their own words:\nHeat plus industry"
    )
    assert answer_text(part, "and biomass").endswith("heat, industry\nand biomass")


def test_answers_text_lists_the_picks_then_the_words_for_the_rest() -> None:
    picked = {"key": "sectors", "values": ["all"]}
    typed = {"key": "carriers", "values": []}
    other = {"key": "industry_heat", "values": []}
    assert answers_text([picked, typed], "hydrogen") == (
        "Answer to the sectors question: all\n"
        "The carriers question, in their own words:\nhydrogen"
    )
    assert answers_text([picked, typed, other], "") == (
        "Answer to the sectors question: all\n"
        "The carriers and industry_heat questions: none given"
    )
    assert answers_text([picked, {"key": "carriers", "values": ["h2"]}], "") == (
        "Answer to the sectors question: all\nAnswer to the carriers question: h2"
    )
    # One card reads as before.
    assert answers_text([typed], "hydrogen") == answer_text(typed, "hydrogen")


def test_the_fake_llm_scripts_a_card() -> None:
    call = parse_directive(
        "!ask sectors multi Which sectors?\nheat|Heat|The question itself|default\n"
        "industry|Industry\n"
    )
    assert call is not None
    assert call.name == "ask_user"
    assert call.arguments["key"] == "sectors"
    assert call.arguments["kind"] == "multi"
    assert call.arguments["question"] == "Which sectors?"
    assert call.arguments["options"] == [
        {
            "value": "heat",
            "label": "Heat",
            "detail": "The question itself",
            "default": True,
        },
        {"value": "industry", "label": "Industry"},
    ]
    bare = parse_directive("!ask foresight Myopic or perfect?")
    assert bare is not None
    assert bare.name == "ask_user"


def test_the_fake_llm_scripts_a_batch_of_cards_in_one_step() -> None:
    calls = parse_directives(
        "!ask sectors Which sectors?\nall|All\nelectricity|Electricity\n"
        "!ask carriers open Which technology?\n"
        "!ask industry_heat How is heat treated?\nbands|Bands||default\nexo|Shipped\n"
    )
    assert [c.name for c in calls] == ["ask_user"] * 3
    keys = [c.arguments["key"] for c in calls]
    assert keys == ["sectors", "carriers", "industry_heat"]
    assert calls[1].arguments == {
        "key": "carriers",
        "question": "Which technology?",
        "kind": "open",
        "options": [],
    }
    assert calls[2].arguments["options"][0] == {
        "value": "bands",
        "label": "Bands",
        "default": True,
    }
    assert parse_directives("!skill study") == [parse_directive("!skill study")]
    assert parse_directives("just words") == []


# --- the answer's round trip ---------------------------------------------------


@pytest.fixture
def app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """No routers: the opener is called directly. The provider probe is stubbed."""
    stub_models_fetch(monkeypatch, {"data": [{"id": "stub-model"}]})
    return app_factory(mode="server", agent_llm_api_key="sk-test")


def _session_with_card(
    db: Session, card_id: str = "c1", *, more: tuple[str, ...] = ()
) -> AgentSession:
    """A session whose last reply is complete and carries a sectors card, plus
    one open card per key in `more` (ids `c2`, `c3`, ...): a batch."""
    user = db.query(User).first()
    assert user is not None
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    prompt = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": "Spain?"}]},
    )
    db.add(prompt)
    db.flush()
    card = QuestionPart(
        type="question",
        id=card_id,
        key="sectors",
        position=4,
        total=14,
        question="Which sectors?",
        kind="single",
        options=SECTORS,
    )
    others = [
        card.model_copy(update={"id": f"c{i}", "key": key, "position": None})
        for i, key in enumerate(more, start=2)
    ]
    db.add(
        AgentMessage(
            session_id=session.id,
            prompt_id=prompt.id,
            role="assistant",
            status=MessageStatus.COMPLETE,
            parts={
                "version": 1,
                "parts": [
                    {"type": "text", "text": "First, the sectors."},
                    card.model_dump(mode="json"),
                    *(c.model_dump(mode="json") for c in others),
                ],
            },
        )
    )
    db.commit()
    db.refresh(session)
    return session


def test_the_open_cards_are_the_last_replys_questions(db: Session) -> None:
    session = _session_with_card(db)
    assert [c.id for c in open_questions(session)] == ["c1"]
    batch = _session_with_card(db, more=("carriers", "industry_heat"))
    assert [(c.id, c.key) for c in open_questions(batch)] == [
        ("c1", "sectors"),
        ("c2", "carriers"),
        ("c3", "industry_heat"),
    ]


def test_a_chosen_answer_rides_the_prompt_row_and_reads_as_the_reply(
    db: Session,
) -> None:
    session = _session_with_card(db)
    message_id = uuid.uuid4()

    open_interactive_turn(
        db,
        session,
        "",
        message_id,
        answers=[AnswerCreate(question_id="c1", values=["electricity"])],
    )

    reply = db.get(AgentMessage, message_id)
    assert reply is not None
    prompt = db.get(AgentMessage, reply.prompt_id)
    assert prompt is not None
    assert prompt.parts["parts"] == [
        {
            "type": "answer",
            "question_id": "c1",
            "key": "sectors",
            "values": ["electricity"],
        }
    ]
    assert prompt_text(prompt) == "Answer to the sectors question: electricity"
    turn = build_turn_input(db, reply)
    assert turn.prompt == "Answer to the sectors question: electricity"
    # The card's turn is history, recorded or not; the answer is the prompt.
    assert all(
        "Answer to" not in entry.content
        for entry in turn.history
        if entry.kind in ("text", "summary")
    )


def test_a_typed_reply_to_the_card_keeps_its_text_and_names_the_key(
    db: Session,
) -> None:
    session = _session_with_card(db)
    message_id = uuid.uuid4()

    open_interactive_turn(
        db,
        session,
        "Heat plus industry",
        message_id,
        answers=[AnswerCreate(question_id="c1")],
    )

    reply = db.get(AgentMessage, message_id)
    assert reply is not None
    prompt = db.get(AgentMessage, reply.prompt_id)
    assert prompt is not None
    assert [p["type"] for p in prompt.parts["parts"]] == ["answer", "text"]
    assert prompt.parts["parts"][0]["values"] == []
    assert build_turn_input(db, reply).prompt == (
        "Answer to the sectors question, in their own words:\nHeat plus industry"
    )


def test_a_batchs_answers_ride_one_prompt_row_in_card_order(db: Session) -> None:
    session = _session_with_card(db, more=("carriers", "industry_heat"))
    message_id = uuid.uuid4()

    open_interactive_turn(
        db,
        session,
        "",
        message_id,
        answers=[
            AnswerCreate(question_id="c3", values=["bands"]),
            AnswerCreate(question_id="c1", values=["all"]),
            AnswerCreate(question_id="c2", values=["none"]),
        ],
    )

    reply = db.get(AgentMessage, message_id)
    assert reply is not None
    prompt = db.get(AgentMessage, reply.prompt_id)
    assert prompt is not None
    assert [(p["key"], p["values"]) for p in prompt.parts["parts"]] == [
        ("industry_heat", ["bands"]),
        ("sectors", ["all"]),
        ("carriers", ["none"]),
    ]
    assert build_turn_input(db, reply).prompt == (
        "Answer to the industry_heat question: bands\n"
        "Answer to the sectors question: all\n"
        "Answer to the carriers question: none"
    )


def test_a_typed_reply_answers_the_cards_of_a_batch_not_picked_on(
    db: Session,
) -> None:
    session = _session_with_card(db, more=("carriers",))
    message_id = uuid.uuid4()

    open_interactive_turn(
        db,
        session,
        "hydrogen, please",
        message_id,
        answers=[
            AnswerCreate(question_id="c1", values=["all"]),
            AnswerCreate(question_id="c2"),
        ],
    )

    reply = db.get(AgentMessage, message_id)
    assert reply is not None
    assert build_turn_input(db, reply).prompt == (
        "Answer to the sectors question: all\n"
        "The carriers question, in their own words:\nhydrogen, please"
    )


@pytest.mark.parametrize(
    ("answers", "content", "reason"),
    [
        ([AnswerCreate(question_id="stale", values=["all"])], "", "No open"),
        (
            [
                AnswerCreate(question_id="c1", values=["all"]),
                AnswerCreate(question_id="c1", values=["electricity"]),
            ],
            "",
            "No open",
        ),
        ([AnswerCreate(question_id="c1", values=["all"])], "", "carriers card"),
    ],
    ids=["not-open", "twice", "one-left-without-text"],
)
def test_an_answer_that_misses_the_open_cards_is_refused(
    db: Session, answers: list[AnswerCreate], content: str, reason: str
) -> None:
    session = _session_with_card(db, more=("carriers",))

    with pytest.raises(NoOpenQuestionError, match=reason):
        open_interactive_turn(db, session, content, uuid.uuid4(), answers=answers)
    # Nothing was added: the session still ends on the cards' reply.
    assert len(session.messages) == 2


def test_a_plain_reply_still_opens_without_an_answer(db: Session) -> None:
    """The prose path: a typed message with no answer part works as before."""
    session = _session_with_card(db)
    message_id = uuid.uuid4()
    open_interactive_turn(db, session, "All sectors please", message_id)
    reply = db.get(AgentMessage, message_id)
    assert reply is not None
    assert build_turn_input(db, reply).prompt == "All sectors please"
