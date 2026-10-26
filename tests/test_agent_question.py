"""The interview's question card: `ask_user`, its part, the halt it causes,
the answer's round trip through the turn opener, and the fake LLM's directive."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError
from pydantic_ai import ModelRetry

from pypsa_app.backend.agent.context import TREE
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
    AgentMessageCreate,
    AgentMessageParts,
    AnswerCreate,
    QuestionOption,
    QuestionPart,
    QuestionPreset,
)
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent.errors import NoOpenQuestionError
from pypsa_app.backend.services.agent.turn_input import build_turn_input
from pypsa_app.backend.services.agent.turn_open import (
    open_interactive_turn,
    open_question,
)
from pypsa_app.backend.services.agent.turn_sink import NewPart, place
from pypsa_app.backend.services.agent.versions import answer_text, prompt_text
from tests.helpers.agent import bare_deps, tool_names
from tests.helpers.agent_llm import stub_models_fetch
from tests.helpers.fakellm import parse_directive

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


async def test_ask_user_emits_the_part_halts_and_names_the_key() -> None:
    deps = bare_deps()

    result = await ask_user(
        _Ctx(deps, "c7"), "sectors", "Which sectors?", "single", options=SECTORS
    )

    assert result["asked"] == "sectors"
    assert result["question_id"] == "c7"
    assert deps.asked == "sectors"
    assert deps.halt is not None
    event = deps.events.get_nowait()
    assert isinstance(event, NewPart)
    part = event.part
    assert isinstance(part, QuestionPart)
    assert (part.id, part.key, part.position, part.total) == ("c7", "sectors", 4, 14)
    assert part.kind == "single"
    assert [o.value for o in part.options] == ["all", "electricity"]
    assert part.options[0].default
    # The halt notice names the card, not a monitor.
    assert "The sectors card is on screen" in monitor_notice(deps)
    assert "never restate the question" in monitor_notice(deps)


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


async def test_a_second_card_in_one_turn_is_refused() -> None:
    deps = bare_deps()
    await ask_user(_Ctx(deps), "sectors", "Which?", "single", options=SECTORS)

    result = await ask_user(_Ctx(deps, "c2"), "carriers", "Which?", "open")

    assert "one card per turn" in result["error"]
    assert deps.asked == "sectors"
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
    assert deps.asked is None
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
        content="", answer=AnswerCreate(question_id="c1", values=["heat"])
    )
    assert body.answer is not None
    with pytest.raises(ValidationError):
        AgentMessageCreate(content="  ")
    with pytest.raises(ValidationError):
        AgentMessageCreate(content="", answer=AnswerCreate(question_id="c1"))


def test_answer_text_reads_as_the_users_reply_to_the_key() -> None:
    part = {"key": "sectors", "values": ["heat", "industry"]}
    assert answer_text(part, "") == "Answer to the sectors question: heat, industry"
    assert answer_text({"key": "sectors", "values": []}, "Heat plus industry") == (
        "Answer to the sectors question, in their own words:\nHeat plus industry"
    )
    assert answer_text(part, "and biomass").endswith("heat, industry\nand biomass")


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


# --- the answer's round trip ---------------------------------------------------


@pytest.fixture
def app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """No routers: the opener is called directly. The provider probe is stubbed."""
    stub_models_fetch(monkeypatch, {"data": [{"id": "stub-model"}]})
    return app_factory(mode="server", agent_llm_api_key="sk-test")


def _session_with_card(db: Session, card_id: str = "c1") -> AgentSession:
    """A session whose last reply is complete and carries a sectors card."""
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
                ],
            },
        )
    )
    db.commit()
    db.refresh(session)
    return session


def test_the_open_card_is_the_last_replys_question(db: Session) -> None:
    session = _session_with_card(db)
    card = open_question(session)
    assert card is not None
    assert card.id == "c1"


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
        answer=AnswerCreate(question_id="c1", values=["electricity"]),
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
        answer=AnswerCreate(question_id="c1"),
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


def test_an_answer_to_a_card_that_is_not_open_is_refused(db: Session) -> None:
    session = _session_with_card(db)

    with pytest.raises(NoOpenQuestionError):
        open_interactive_turn(
            db,
            session,
            "",
            uuid.uuid4(),
            answer=AnswerCreate(question_id="stale", values=["all"]),
        )
    # Nothing was added: the session still ends on the card's reply.
    assert len(session.messages) == 2


def test_a_plain_reply_still_opens_without_an_answer(db: Session) -> None:
    """The prose path: a typed message with no answer part works as before."""
    session = _session_with_card(db)
    message_id = uuid.uuid4()
    open_interactive_turn(db, session, "All sectors please", message_id)
    reply = db.get(AgentMessage, message_id)
    assert reply is not None
    assert build_turn_input(db, reply).prompt == "All sectors please"
