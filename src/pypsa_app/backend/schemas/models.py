"""The registry listing's wire shape, shared by the models route and the agent tool."""

from typing import Literal

from pydantic import BaseModel

from knowledge import ModelEntry


class ModelSummary(BaseModel):
    """One registered model: its public card and the counts derived from its tree."""

    id: str
    display_name: str
    status: Literal["curated", "experimental", "deprecated"]
    description: str
    repository: str
    documentation: str | None
    license: str | None
    model_class: str
    scope: str
    resolution: str
    sectors: list[str]
    currency: str
    maintainers: list[str]
    pinned_ref: str
    cards: int
    scorecards: int

    @classmethod
    def from_entry(cls, entry: ModelEntry) -> "ModelSummary":
        manifest = entry.manifest
        return cls(
            id=manifest.id,
            display_name=manifest.display_name,
            status=manifest.status,
            **manifest.card.model_dump(),
            pinned_ref=manifest.workflow.pinned_ref,
            cards=entry.cards,
            scorecards=entry.scorecards,
        )


class ModelListResponse(BaseModel):
    """The registry listing and the id a new project falls back to."""

    default_model: str
    models: list[ModelSummary]
