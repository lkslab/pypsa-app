"""The decision model's wire shapes: named questions in, typed answers out.

A `noul` question wants a yes/no probability, a `choice` one of several
options and a `score` a position on an ordered scale. Shared by the agent's
`decide` (which adds an emulation fallback) and the services that ask the
decision model directly.
"""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field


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


# `confidence` is the model's own, when it reports one: the endpoint sends
# none with a noul answer and may leave it off a choice or score; emulation
# always sets 1.0. `probabilities` is empty when the endpoint sends none.


class NoulAnswer(BaseModel):
    type: Literal["noul"]
    p_yes: float
    confidence: float | None = None


class ChoiceAnswer(BaseModel):
    type: Literal["choice"]
    choice: str
    probabilities: dict[str, float]
    confidence: float | None = None


class ScoreAnswer(BaseModel):
    type: Literal["score"]
    # One entry of the question's scale.
    position: str
    # Keyed by scale entry.
    probabilities: dict[str, float]
    confidence: float | None = None


DecisionAnswer = Annotated[
    NoulAnswer | ChoiceAnswer | ScoreAnswer, Field(discriminator="type")
]


class DecisionResponse(BaseModel):
    answers: dict[str, DecisionAnswer]
    # The decision model's usage.cost, None when the answers were emulated.
    cost: float | None = None


__all__ = [
    "ChoiceAnswer",
    "ChoiceQuestion",
    "DecisionAnswer",
    "DecisionQuestion",
    "DecisionResponse",
    "NoulAnswer",
    "NoulQuestion",
    "ScoreAnswer",
    "ScoreQuestion",
    "Unique",
]
