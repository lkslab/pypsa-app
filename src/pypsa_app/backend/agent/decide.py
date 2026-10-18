"""Structured decisions over a state: named questions in, typed answers out.

`decide` serves a `noul` (yes/no probability), `choice` (one of several
options) or `score` (a position on an ordered scale) question set. A
`"decision"`-kind model is OpenRouter's Jev, called over HTTP; any failure
there, and every `"chat"`-kind model, goes through emulation instead: one
structured-output run of the module-level `decision_agent` per question, its
answers carrying confidence 1.0 and a degenerate probability distribution.
Only an emulation failure is an error, `DecisionError`.
"""

import logging
from typing import Annotated, Any, Literal

import httpx
from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    ValidationError,
    create_model,
    field_validator,
)
from pydantic_ai import Agent

from pypsa_app.backend.agent import telemetry
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.llm import build_model
from pypsa_app.backend.schemas.turn import ModelConfig

logger = logging.getLogger(__name__)

# Well under the retitle's shared TITLE_TIMEOUT (15s), so a hung Jev endpoint
# leaves room for the emulation fallback and the title request.
JEV_TIMEOUT_SECONDS = 5.0


def _unique(values: list[str]) -> list[str]:
    if len(set(values)) != len(values):
        msg = "entries must be unique"
        raise ValueError(msg)
    return values


Unique = Annotated[list[str], Field(min_length=2), AfterValidator(_unique)]


class NoulQuestion(BaseModel):
    type: Literal["noul"]
    instructions: str


class ChoiceQuestion(BaseModel):
    type: Literal["choice"]
    instructions: str
    options: Unique


class ScoreQuestion(BaseModel):
    type: Literal["score"]
    instructions: str
    scale: Unique


DecisionQuestion = Annotated[
    NoulQuestion | ChoiceQuestion | ScoreQuestion, Field(discriminator="type")
]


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


class NoulAnswer(BaseModel):
    type: Literal["noul"]
    p_yes: float
    confidence: float


class ChoiceAnswer(BaseModel):
    type: Literal["choice"]
    choice: str
    probabilities: dict[str, float]
    confidence: float


class ScoreAnswer(BaseModel):
    type: Literal["score"]
    position: str
    probabilities: dict[str, float]
    confidence: float


DecisionAnswer = Annotated[
    NoulAnswer | ChoiceAnswer | ScoreAnswer, Field(discriminator="type")
]


class DecisionResponse(BaseModel):
    answers: dict[str, DecisionAnswer]
    # Jev's usage.cost, None when the answers were emulated.
    cost: float | None = None


class DecisionError(Exception):
    """Emulation failed. `str(error)` is client-facing: no paths, no secrets."""


decision_agent: Agent[None, Any] = Agent(instructions=TREE.render("decision-emulation"))


def _jev_url(base_url: str) -> str:
    return f"{base_url.rstrip('/').removesuffix('/v1')}/alpha/decisions"


def _jev_questions(questions: dict[str, DecisionQuestion]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, question in questions.items():
        entry: dict[str, Any] = {
            "type": question.type,
            "instructions": question.instructions,
        }
        if isinstance(question, ChoiceQuestion):
            entry["criteria"] = question.options
        elif isinstance(question, ScoreQuestion):
            entry["criteria"] = question.scale
        out[name] = entry
    return out


def _parse_jev_answer(question: DecisionQuestion, raw: dict[str, Any]) -> Any:
    """One Jev answer as ours; raises on a type or option mismatch."""
    if raw["type"] != question.type:
        msg = "answer type does not match the question"
        raise ValueError(msg)
    confidence = float(raw["confidence"])
    if isinstance(question, NoulQuestion):
        return NoulAnswer(type="noul", p_yes=float(raw["noul"]), confidence=confidence)
    probabilities = {str(k): float(v) for k, v in raw["probabilities"].items()}
    if isinstance(question, ChoiceQuestion):
        if raw["choice"] not in question.options:
            msg = "answer choice is not one of the options"
            raise ValueError(msg)
        return ChoiceAnswer(
            type="choice",
            choice=raw["choice"],
            probabilities=probabilities,
            confidence=confidence,
        )
    if raw["score"] not in question.scale:
        msg = "answer score is not on the scale"
        raise ValueError(msg)
    return ScoreAnswer(
        type="score",
        position=raw["score"],
        probabilities=probabilities,
        confidence=confidence,
    )


async def _ask_jev(
    request: DecisionRequest, http: httpx.AsyncClient | None
) -> DecisionResponse:
    config = request.model
    headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
    body = {
        "model": config.model,
        "state": request.state,
        "questions": _jev_questions(request.questions),
    }
    owned = http is None
    client = http or httpx.AsyncClient(timeout=JEV_TIMEOUT_SECONDS)
    try:
        response = await client.post(
            _jev_url(config.base_url), json=body, headers=headers
        )
    finally:
        if owned:
            await client.aclose()
    response.raise_for_status()
    payload = response.json()
    raw_answers = payload["answers"]
    answers = {
        name: _parse_jev_answer(question, raw_answers[name])
        for name, question in request.questions.items()
    }
    cost = payload.get("usage", {}).get("cost")
    return DecisionResponse(
        answers=answers, cost=float(cost) if cost is not None else None
    )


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


async def decide(
    request: DecisionRequest, *, http: httpx.AsyncClient | None = None
) -> DecisionResponse:
    """Answer every question over `request.state`. Raises `DecisionError` only
    when emulation, the total fallback, fails."""
    with telemetry.role_span("decision") as span:
        if request.model.kind == "decision":
            try:
                response = await _ask_jev(request, http)
            except (
                httpx.HTTPError,
                httpx.InvalidURL,
                ValidationError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ):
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
