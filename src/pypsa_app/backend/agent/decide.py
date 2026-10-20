"""Structured decisions over a state: named questions in, typed answers out.

`decide` serves a `noul` (yes/no probability), `choice` (one of several
options) or `score` (a position on an ordered scale) question set. A
`"decision"`-kind model is OpenRouter's Jev, asked over HTTP by
`services.agent.jev`; any failure there, and every `"chat"`-kind model, goes
through emulation instead: one structured-output run of the module-level
`decision_agent` per question, its answers carrying confidence 1.0 and a
degenerate probability distribution. Only an emulation failure is an error,
`DecisionError`.
"""

import logging
from typing import Any, Literal

from pydantic import BaseModel, create_model, field_validator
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


async def _emulate(request: DecisionRequest) -> DecisionResponse:
    model = build_model(request.fallback or request.model)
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
