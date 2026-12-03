"""Scoping-question batches: the rules a batch must meet, and its placement."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import OPEN_STATUSES, MessageStatus
from pypsa_app.backend.schemas.questions import (
    AnswerPart,
    AskPart,
    ChoiceDraft,
    ChoiceQuestion,
    NumberDraft,
    NumberQuestion,
    Question,
    QuestionAnswer,
    QuestionDraft,
    TextDraft,
    TextQuestion,
)
from pypsa_app.backend.services.study.specs import required_keys

if TYPE_CHECKING:
    from pypsa_app.backend.models import AgentMessage, AgentSession
    from pypsa_app.backend.workflows.profile import WorkflowProfile

MAX_QUESTIONS = 5
MIN_OPTIONS = 2
MAX_OPTIONS = 4
MAX_READINGS = 3


class BatchError(ValueError):
    """A batch the agent can fix and send again; the message says how."""


def _check_draft(draft: QuestionDraft) -> None:
    if isinstance(draft, ChoiceDraft):
        if not MIN_OPTIONS <= len(draft.options) <= MAX_OPTIONS:
            msg = f"{draft.key}: a choice has {MIN_OPTIONS} to {MAX_OPTIONS} options"
            raise BatchError(msg)
        defaults = sum(option.default for option in draft.options)
        if defaults > 1 and not draft.multiple:
            msg = f"{draft.key}: a single choice has at most one default option"
            raise BatchError(msg)
    elif isinstance(draft, NumberDraft):
        if draft.presets and draft.fields:
            msg = f"{draft.key}: a number takes presets or fields, not both"
            raise BatchError(msg)
    elif isinstance(draft, TextDraft) and len(draft.readings) > MAX_READINGS:
        msg = f"{draft.key}: a question has at most {MAX_READINGS} readings"
        raise BatchError(msg)


def place_batch(
    drafts: list[QuestionDraft],
    profile: WorkflowProfile | None,
    *,
    numbered: bool = True,
) -> AskPart:
    """Validate a batch and give each question its id and, for a required key, its
    place among the profile's required keys. Outside a study (`numbered` false) no
    question gets a place."""
    if not drafts:
        msg = "ask at least one question"
        raise BatchError(msg)
    if len(drafts) > MAX_QUESTIONS:
        msg = f"ask at most {MAX_QUESTIONS} questions in one batch"
        raise BatchError(msg)
    keys = [draft.key for draft in drafts]
    for key in keys:
        if keys.count(key) > 1:
            msg = f"duplicate key {key!r}: each question needs its own key"
            raise BatchError(msg)
    required = required_keys(profile) if numbered else ()
    placed: list[Question] = []
    for draft in drafts:
        _check_draft(draft)
        position = required.index(draft.key) + 1 if draft.key in required else None
        total = len(required) if position is not None else None
        fields = {
            **draft.model_dump(),
            "id": str(uuid4()),
            "position": position,
            "total": total,
        }
        match draft:
            case ChoiceDraft():
                placed.append(ChoiceQuestion(**fields))
            case NumberDraft():
                placed.append(NumberQuestion(**fields))
            case TextDraft():
                placed.append(TextQuestion(**fields))
    return AskPart(type="ask", questions=placed)


def open_batch(session: AgentSession, reply: AgentMessage | None) -> AskPart | None:
    """The batch `reply`, the session's last reply, asked while it waits for answers."""
    if reply is None or reply.status != MessageStatus.COMPLETE:
        return None
    if any(m.status in OPEN_STATUSES for m in session.messages):
        return None
    for part in (reply.parts or {}).get("parts", []):
        if part.get("type") == "ask":
            return AskPart.model_validate(part)
    return None


def _as_float(value: str, key: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    if not math.isfinite(number):
        msg = f"{key}: {value!r} is not a number"
        raise UnprocessableError(msg)
    return number


def _check_choice(question: ChoiceQuestion, values: list[str]) -> bool:
    key = question.key
    allowed = {option.value for option in question.options}
    if len(values) != len(set(values)):
        msg = f"{key}: an answer is given twice"
        raise UnprocessableError(msg)
    if len(values) > 1 and not question.multiple:
        msg = f"{key}: pick one option"
        raise UnprocessableError(msg)
    others = sum(value not in allowed for value in values)
    if others > 1:
        msg = f"{key}: give at most one answer that is not an option"
        raise UnprocessableError(msg)
    return others == 1


def _check_number(question: NumberQuestion, values: list[str]) -> None:
    key = question.key
    if not question.fields:
        if len(values) > 1:
            msg = f"{key}: give one number"
            raise UnprocessableError(msg)
        for value in values:
            _as_float(value, key)
        return
    names = {field.name for field in question.fields}
    seen: set[str] = set()
    for value in values:
        name, sep, number = value.partition("=")
        if not sep or name not in names:
            msg = f"{key}: {value!r} is not name=<number> with a known name"
            raise UnprocessableError(msg)
        if name in seen:
            msg = f"{key}: {name!r} is given twice"
            raise UnprocessableError(msg)
        seen.add(name)
        _as_float(number, key)


def _check_values(question: Question, values: list[str]) -> bool:
    """Validate one question's values and return whether a choice answer is an Other.

    An empty list is an unanswered question and always passes.
    """
    key = question.key
    if any(not value.strip() for value in values):
        msg = f"{key}: an answer cannot be empty"
        raise UnprocessableError(msg)
    if isinstance(question, ChoiceQuestion):
        return _check_choice(question, values)
    if isinstance(question, NumberQuestion):
        _check_number(question, values)
    elif len(values) > 1:
        msg = f"{key}: give one answer"
        raise UnprocessableError(msg)
    return False


def answer_parts(
    batch: AskPart, answers: list[QuestionAnswer], content: str
) -> list[dict[str, Any]]:
    """One answer part per batch question, in batch order.

    Refuses a batch with no answer and no text.
    """
    by_id = {question.id: question for question in batch.questions}
    picked: dict[str, list[str]] = {}
    for answer in answers:
        if answer.question_id not in by_id:
            msg = f"unknown question {answer.question_id!r}"
            raise UnprocessableError(msg)
        if answer.question_id in picked:
            msg = f"question {answer.question_id!r} is answered twice"
            raise UnprocessableError(msg)
        picked[answer.question_id] = answer.values
    parts: list[dict[str, Any]] = []
    for question in batch.questions:
        values = picked.get(question.id, [])
        other = _check_values(question, values)
        if other and isinstance(question, ChoiceQuestion):
            allowed = {option.value for option in question.options}
            values = [v for v in values if v in allowed] + [
                v for v in values if v not in allowed
            ]
        part = AnswerPart(
            type="answer",
            question_id=question.id,
            key=question.key,
            values=values,
            other=other,
        )
        parts.append(part.model_dump())
    if not any(part["values"] for part in parts) and not content.strip():
        msg = "answer at least one question or write something"
        raise UnprocessableError(msg)
    return parts
