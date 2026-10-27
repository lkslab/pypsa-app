"""Yes/no decisions over a state, one transport per `request.model.kind`.

A `decision` kind is one POST to the Decisions endpoint, a `chat` kind runs
`decision_agent` per question. Neither falls back to the other, and both raise
`DecisionError`.
"""

import logging
from typing import Any, Literal

import httpx
from pydantic import BaseModel
from pydantic_ai import Agent

from pypsa_app.backend.agent import model, telemetry
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.schemas.turn import ModelConfig

logger = logging.getLogger(__name__)

# Well under the retitle's TITLE_TIMEOUT (agent/turn_job.py), so a hung decision
# endpoint leaves room for the title request.
DECISION_TIMEOUT_SECONDS = 5.0

_DECISION_FAILED = "the decision could not be produced by the configured model"


class NoulQuestion(BaseModel):
    type: Literal["noul"]
    instructions: str


class DecisionRequest(BaseModel):
    model: ModelConfig
    state: str
    questions: dict[str, NoulQuestion]
    # Logging only.
    subject_id: str


class NoulAnswer(BaseModel):
    type: Literal["noul"]
    p_yes: float
    confidence: float


class DecisionResponse(BaseModel):
    answers: dict[str, NoulAnswer]
    # The endpoint's usage.cost, None when the model answered as structured output.
    cost: float | None = None


class DecisionPick(BaseModel):
    answer: Literal["yes", "no"]


class DecisionError(Exception):
    """The decision failed. `str(error)` is client-facing: no paths, no secrets."""


decision_agent: Agent[None, Any] = Agent(instructions=TREE.render("decision-judge"))


def _parse_answer(question: NoulQuestion, raw: dict[str, Any]) -> NoulAnswer:
    """One endpoint answer as ours; raises on a type mismatch."""
    if raw["type"] != question.type:
        msg = "answer type does not match the question"
        raise ValueError(msg)
    return NoulAnswer(
        type="noul", p_yes=float(raw["noul"]), confidence=float(raw["confidence"])
    )


async def _post(request: DecisionRequest) -> DecisionResponse:
    config = request.model
    headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
    body = {
        "model": config.model,
        "state": request.state,
        "questions": {
            name: {"type": q.type, "instructions": q.instructions}
            for name, q in request.questions.items()
        },
    }
    async with httpx.AsyncClient(timeout=DECISION_TIMEOUT_SECONDS) as client:
        response = await client.post(config.base_url, json=body, headers=headers)
    response.raise_for_status()
    payload = response.json()
    raw_answers = payload["answers"]
    answers = {
        name: _parse_answer(question, raw_answers[name])
        for name, question in request.questions.items()
    }
    cost = (payload.get("usage") or {}).get("cost")
    return DecisionResponse(
        answers=answers, cost=float(cost) if cost is not None else None
    )


async def _structured(request: DecisionRequest) -> DecisionResponse:
    built = model.build_model(request.model)
    answers: dict[str, NoulAnswer] = {}
    for name, question in request.questions.items():
        prompt = (
            f"<state>\n{request.state}\n</state>\n"
            f"<question>\n{question.instructions}\n</question>\n"
            "Answer with one of: yes, no."
        )
        result = await decision_agent.run(prompt, model=built, output_type=DecisionPick)
        picked = result.output.answer
        answers[name] = NoulAnswer(
            type="noul", p_yes=1.0 if picked == "yes" else 0.0, confidence=1.0
        )
    return DecisionResponse(answers=answers, cost=None)


async def decide(request: DecisionRequest) -> DecisionResponse:
    """Answer every question over `request.state`, raising `DecisionError` when the
    transport fails."""
    extra = {"subject_id": request.subject_id}
    with telemetry.role_span("decision") as span:
        if request.model.kind == "decision":
            try:
                response = await _post(request)
            except (
                httpx.HTTPError,
                httpx.InvalidURL,
                ValueError,
                KeyError,
                TypeError,
            ) as exc:
                logger.warning("decision failed", extra=extra, exc_info=True)
                raise DecisionError(_DECISION_FAILED) from exc
        else:
            try:
                response = await _structured(request)
            except Exception as exc:
                logger.warning("decision failed", extra=extra, exc_info=True)
                raise DecisionError(_DECISION_FAILED) from exc
        if response.cost is not None:
            span.set_attribute(telemetry.ATTR_DECISION_COST, response.cost)
        return response
