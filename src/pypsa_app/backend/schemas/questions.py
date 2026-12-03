"""Scoping questions the agent asks as cards, and the answers that come back."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field


class ChoiceOption(BaseModel):
    value: str
    label: str
    detail: str | None = None
    default: bool = False


class NumberPreset(BaseModel):
    value: float
    tag: str | None = None


class NumberField(BaseModel):
    name: str
    label: str
    default: float | None = None


class ChoiceDraft(BaseModel):
    kind: Literal["choice"]
    key: str
    question: str
    hint: str | None = None
    options: list[ChoiceOption]
    multiple: bool = False


class NumberDraft(BaseModel):
    kind: Literal["number"]
    key: str
    question: str
    hint: str | None = None
    presets: list[NumberPreset] = Field(default_factory=list)
    fields: list[NumberField] = Field(default_factory=list)
    unit: str | None = None


class TextDraft(BaseModel):
    kind: Literal["text"]
    key: str
    question: str
    hint: str | None = None
    readings: list[str] = Field(default_factory=list)


QuestionDraft = Annotated[
    ChoiceDraft | NumberDraft | TextDraft, Field(discriminator="kind")
]


class ChoiceQuestion(ChoiceDraft):
    id: str
    position: int | None = None
    total: int | None = None


class NumberQuestion(NumberDraft):
    id: str
    position: int | None = None
    total: int | None = None


class TextQuestion(TextDraft):
    id: str
    position: int | None = None
    total: int | None = None


Question = Annotated[
    ChoiceQuestion | NumberQuestion | TextQuestion, Field(discriminator="kind")
]


class AskPart(BaseModel):
    """A batch of questions, drawn as cards after the assistant's text."""

    type: Literal["ask"]
    questions: list[Question]


class AnswerPart(BaseModel):
    """One answered question, stored on the user's message."""

    type: Literal["answer"]
    question_id: str
    key: str
    values: list[str]
    # The last value is free text, not one of the choice's options.
    other: bool = False


class QuestionAnswer(BaseModel):
    """One answer in a message body: a number as text, a field as `name=number`."""

    question_id: str
    values: list[str]
