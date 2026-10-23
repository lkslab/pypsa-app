"""The decision model over HTTP: OpenRouter's Jev, `POST .../alpha/decisions`.

`ask_jev` sends one state and a set of named questions and parses the typed
answers. Every failure, from an unreachable endpoint to an answer outside a
question's options, is a `JevError` whose detail names the cause and nothing
else (no URL, no key). The agent's `decide` adds an emulation fallback on top;
a service that wants the decision model or nothing calls this directly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
from pydantic import ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.schemas.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionResponse,
    NoulAnswer,
    NoulQuestion,
    ScoreAnswer,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pypsa_app.backend.schemas.decision import DecisionQuestion
    from pypsa_app.backend.schemas.turn import ModelConfig

# Well under the retitle's shared TITLE_TIMEOUT (15s), so a hung endpoint
# leaves room for the emulation fallback and the title request.
JEV_TIMEOUT_SECONDS = 5.0


class JevError(DomainError):
    """The decision model gave no usable answer. `detail` is client-facing."""

    status_code = 502

    def __init__(self, detail: str, *, upstream_status: int | None = None) -> None:
        super().__init__(detail)
        # The endpoint's HTTP status when it answered with an error, else None.
        self.upstream_status = upstream_status


def jev_url(base_url: str) -> str:
    """The decisions endpoint beside an OpenAI-style `base_url` (`/v1` dropped)."""
    return f"{base_url.rstrip('/').removesuffix('/v1')}/alpha/decisions"


def jev_questions(questions: Mapping[str, DecisionQuestion]) -> dict[str, Any]:
    """The questions as the endpoint wants them: a choice's `criteria` is a
    record keyed by option (each option describes itself), a score's the scale
    as a list."""
    out: dict[str, Any] = {}
    for name, question in questions.items():
        entry: dict[str, Any] = {
            "type": question.type,
            "instructions": question.instructions,
        }
        if isinstance(question, ChoiceQuestion):
            entry["criteria"] = {option: option for option in question.options}
        elif isinstance(question, NoulQuestion):
            pass
        else:
            entry["criteria"] = question.scale
        out[name] = entry
    return out


def parse_answer(question: DecisionQuestion, raw: dict[str, Any]) -> Any:
    """One raw answer as ours; raises `ValueError` on a type or option mismatch.

    The endpoint sends `confidence` with a choice or score answer and never
    with a noul; `probabilities` may be left off. A score comes back as a
    number on the scale's index with a `legend` from index to entry, and its
    probabilities keyed by index; both are mapped back onto the scale's
    entries, through the legend when there is one and else by index (a score
    sent as an entry's name is taken as is).
    """
    if raw["type"] != question.type:
        msg = "answer type does not match the question"
        raise ValueError(msg)
    raw_confidence = raw.get("confidence")
    confidence = float(raw_confidence) if raw_confidence is not None else None
    if isinstance(question, NoulQuestion):
        return NoulAnswer(type="noul", p_yes=float(raw["noul"]), confidence=confidence)
    raw_probabilities: dict[Any, Any] = raw.get("probabilities") or {}
    if isinstance(question, ChoiceQuestion):
        if raw["choice"] not in question.options:
            msg = "answer choice is not one of the options"
            raise ValueError(msg)
        return ChoiceAnswer(
            type="choice",
            choice=raw["choice"],
            probabilities={str(k): float(v) for k, v in raw_probabilities.items()},
            confidence=confidence,
        )
    legend = {str(k): str(v) for k, v in (raw.get("legend") or {}).items()}
    score = raw["score"]
    position: str | None
    if isinstance(score, str):
        position = score
    else:
        index = round(float(score))
        position = legend.get(str(index))
        if position is None and 0 <= index < len(question.scale):
            position = question.scale[index]
    if position not in question.scale:
        msg = "answer score is not on the scale"
        raise ValueError(msg)

    def entry(key: Any) -> str:
        text = str(key)
        if text in legend:
            return legend[text]
        if text.isdigit() and int(text) < len(question.scale):
            return question.scale[int(text)]
        return text

    return ScoreAnswer(
        type="score",
        position=position,
        probabilities={entry(k): float(v) for k, v in raw_probabilities.items()},
        confidence=confidence,
    )


async def ask_jev(
    config: ModelConfig,
    state: str,
    questions: Mapping[str, DecisionQuestion],
    *,
    http: httpx.AsyncClient | None = None,
    seconds: float = JEV_TIMEOUT_SECONDS,
) -> DecisionResponse:
    """Answer `questions` over `state` with the decision model `config` names.

    `http` is the client to send with (its own timeout applies); without one a
    client with a `seconds` timeout is opened for the call. Raises `JevError`.
    """
    headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
    body = {
        "model": config.model,
        "state": state,
        "questions": jev_questions(questions),
    }
    owned = http is None
    client = http or httpx.AsyncClient(timeout=seconds)
    try:
        response = await client.post(
            jev_url(config.base_url), json=body, headers=headers
        )
    except httpx.TimeoutException as exc:
        msg = f"the decision model did not answer within {seconds:g} s"
        raise JevError(msg) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        msg = f"the decision model could not be reached ({type(exc).__name__})"
        raise JevError(msg) from exc
    finally:
        if owned:
            await client.aclose()
    if response.is_error:
        msg = f"the decision model could not be reached (HTTP {response.status_code})"
        raise JevError(msg, upstream_status=response.status_code)
    try:
        payload = response.json()
        raw_answers = payload["answers"]
        answers = {
            name: parse_answer(question, raw_answers[name])
            for name, question in questions.items()
        }
        cost = payload.get("usage", {}).get("cost")
    except (KeyError, TypeError, ValueError, AttributeError, ValidationError) as exc:
        msg = f"the decision model answered outside the questions ({exc})"
        raise JevError(msg) from exc
    return DecisionResponse(
        answers=answers, cost=float(cost) if cost is not None else None
    )


__all__ = [
    "JEV_TIMEOUT_SECONDS",
    "JevError",
    "ask_jev",
    "jev_questions",
    "jev_url",
    "parse_answer",
]
