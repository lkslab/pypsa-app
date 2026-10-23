"""Structured decisions over a state: named questions in, typed answers out.

`decide` serves a `noul` (yes/no probability), `choice` (one of several
options) or `score` (a position on an ordered scale) question set. A
`"decision"`-kind model is OpenRouter's Jev, asked over HTTP by
`services.agent.jev`; any failure there, and every `"chat"`-kind model, goes
through emulation instead: one structured-output run of the module-level
`decision_agent` answering every question of the request at once, its
answers carrying confidence 1.0 and a degenerate probability distribution.
When that batched run fails (a bad output, an exception) emulation retries
one question per run before giving up. Only an emulation failure is an
error, `DecisionError`.
"""

import logging
from typing import Any, Literal

from pydantic import BaseModel, Field, create_model, field_validator
from pydantic_ai import Agent

from pypsa_app.backend.agent import telemetry
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.llm import build_model
from pypsa_app.backend.schemas.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionAnswer,
    DecisionQuestion,
    DecisionResponse,
    NoulAnswer,
    NoulQuestion,
    ScoreAnswer,
    ScoreQuestion,
)
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.agent.jev import JEV_TIMEOUT_SECONDS, JevError, ask_jev

logger = logging.getLogger(__name__)


class DecisionRequest(BaseModel):
    model: ModelConfig
    # Chat-role config emulation runs on when `model` is a decision model that
    # fails; without it emulation reuses `model`.
    fallback: ModelConfig | None = None
    state: str
    questions: dict[str, DecisionQuestion]
    # Logging only.
    subject_id: str

    @field_validator("fallback")
    @classmethod
    def _fallback_is_not_a_decision_model(
        cls, value: ModelConfig | None
    ) -> ModelConfig | None:
        if value is not None and value.kind == "decision":
            msg = "fallback must be a chat-role config, not a decision model"
            raise ValueError(msg)
        return value


class DecisionError(Exception):
    """Emulation failed. `str(error)` is client-facing: no paths, no secrets."""


decision_agent: Agent[None, Any] = Agent(instructions=TREE.render("decision-emulation"))


def _emulated_answer(question: DecisionQuestion, picked: str) -> Any:
    if isinstance(question, NoulQuestion):
        return NoulAnswer(
            type="noul", p_yes=1.0 if picked == "yes" else 0.0, confidence=1.0
        )
    if isinstance(question, ChoiceQuestion):
        return ChoiceAnswer(
            type="choice",
            choice=picked,
            probabilities={o: float(o == picked) for o in question.options},
            confidence=1.0,
        )
    return ScoreAnswer(
        type="score",
        position=picked,
        probabilities={o: float(o == picked) for o in question.scale},
        confidence=1.0,
    )


def _options(question: DecisionQuestion) -> tuple[str, ...]:
    if isinstance(question, NoulQuestion):
        return ("yes", "no")
    if isinstance(question, ChoiceQuestion):
        return tuple(question.options)
    return tuple(question.scale)


def _batch_output(questions: dict[str, DecisionQuestion]) -> type[BaseModel]:
    """One output model with a field per question, aliased to the question's
    key (so any key works, whatever its spelling): a noul is a bool, a choice
    one of its options, a score one entry of its scale."""
    fields: dict[str, Any] = {}
    for index, (key, question) in enumerate(questions.items()):
        annotation: Any = (
            bool if isinstance(question, NoulQuestion) else Literal[_options(question)]
        )
        fields[f"q{index}"] = (
            annotation,
            Field(alias=key, description=question.instructions),
        )
    return create_model("DecisionBatch", **fields)


def _batch_prompt(request: DecisionRequest) -> str:
    lines = [f"<state>\n{request.state}\n</state>", "<questions>"]
    for key, question in request.questions.items():
        if isinstance(question, NoulQuestion):
            hint = "Answer true for yes, false for no."
        else:
            hint = f"Answer with one of: {', '.join(_options(question))}."
        lines.append(
            f'<question key="{key}">\n{question.instructions}\n{hint}\n</question>'
        )
    lines.append("</questions>")
    lines.append("Answer every question, each by its key.")
    return "\n".join(lines)


async def _emulate_batched(request: DecisionRequest, model: Any) -> DecisionResponse:
    """Every question in one structured-output run."""
    output = _batch_output(request.questions)
    result = await decision_agent.run(
        _batch_prompt(request), model=model, output_type=output
    )
    picked = result.output.model_dump(by_alias=True)
    answers: dict[str, Any] = {}
    for key, question in request.questions.items():
        value = picked[key]
        if isinstance(question, NoulQuestion):
            value = "yes" if value else "no"
        answers[key] = _emulated_answer(question, value)
    return DecisionResponse(answers=answers, cost=None)


async def _emulate_each(request: DecisionRequest, model: Any) -> DecisionResponse:
    """One structured-output run per question; the fallback of the batch."""
    answers: dict[str, Any] = {}
    for name, question in request.questions.items():
        options = _options(question)
        output = create_model(
            "DecisionPick",
            answer=(Literal[options], ...),
        )
        prompt = (
            f"<state>\n{request.state}\n</state>\n"
            f"<question>\n{question.instructions}\n</question>\n"
            f"Answer with one of: {', '.join(options)}."
        )
        result = await decision_agent.run(prompt, model=model, output_type=output)
        picked: str = result.output.answer  # type: ignore[attr-defined]
        answers[name] = _emulated_answer(question, picked)
    return DecisionResponse(answers=answers, cost=None)


async def _emulate(request: DecisionRequest) -> DecisionResponse:
    model = build_model(request.fallback or request.model)
    if not request.questions:
        return DecisionResponse(answers={}, cost=None)
    try:
        return await _emulate_batched(request, model)
    except Exception:
        logger.warning(
            "batched decision emulation failed, retrying one question at a time",
            extra={"subject_id": request.subject_id},
            exc_info=True,
        )
    return await _emulate_each(request, model)


async def decide(request: DecisionRequest, *, http: Any = None) -> DecisionResponse:
    """Answer every question over `request.state`. Raises `DecisionError` only
    when emulation, the total fallback, fails."""
    with telemetry.role_span("decision") as span:
        if request.model.kind == "decision":
            try:
                response = await ask_jev(
                    request.model, request.state, request.questions, http=http
                )
            except JevError:
                logger.warning(
                    "decision model failed, falling back to emulation",
                    extra={"subject_id": request.subject_id},
                    exc_info=True,
                )
            else:
                if response.cost is not None:
                    span.set_attribute(telemetry.ATTR_DECISION_COST, response.cost)
                return response
        try:
            return await _emulate(request)
        except Exception as exc:
            logger.warning(
                "decision emulation failed",
                extra={"subject_id": request.subject_id},
                exc_info=True,
            )
            msg = "the decision could not be produced by the configured model"
            raise DecisionError(msg) from exc


__all__ = [
    "JEV_TIMEOUT_SECONDS",
    "ChoiceAnswer",
    "ChoiceQuestion",
    "DecisionAnswer",
    "DecisionError",
    "DecisionQuestion",
    "DecisionRequest",
    "DecisionResponse",
    "NoulAnswer",
    "NoulQuestion",
    "ScoreAnswer",
    "ScoreQuestion",
    "decide",
    "decision_agent",
]
