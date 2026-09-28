"""Feedback request and response schemas: turn ratings and general reports."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.schemas.common import ListMeta

FeedbackKind = Literal["rating", "bug", "idea", "other"]
ReportKind = Literal["bug", "idea", "other"]
FeedbackTag = Literal[
    "not_factual", "ignored_instructions", "wrong_data", "too_long", "other"
]

# Single source for the chip ids a rating may carry, so the service validates
# against the same tuple the schema's Literal enumerates.
FEEDBACK_TAGS: tuple[str, ...] = (
    "not_factual",
    "ignored_instructions",
    "wrong_data",
    "too_long",
    "other",
)


class FeedbackContext(BaseModel):
    """Where feedback was raised from, captured client-side at submit time."""

    model_config = ConfigDict(extra="forbid")

    route: str = Field(max_length=512)
    app_version: str = Field(max_length=64)
    mode: Literal["local", "server"]
    user_agent: str = Field(max_length=512)
    session_id: UUID | None = None


class RatingRequest(BaseModel):
    """A thumbs rating on one assistant message. The message and rater come
    from the route path and session, never the body."""

    model_config = ConfigDict(extra="forbid")

    rating: Literal[1, -1]
    tags: list[FeedbackTag] = []
    comment: str | None = Field(default=None, max_length=4000)


class FeedbackCreate(BaseModel):
    """A general report (bug, idea, or other), not tied to a message."""

    model_config = ConfigDict(extra="forbid")

    kind: ReportKind
    comment: str = Field(min_length=1, max_length=4000)
    context: FeedbackContext


class FeedbackResponse(BaseModel):
    """One feedback row as its own author sees it, no snapshot or username."""

    id: UUID
    user_id: UUID
    kind: FeedbackKind
    message_id: UUID | None
    rating: int | None
    tags: list[str]
    comment: str | None
    context: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class FeedbackAdminResponse(FeedbackResponse):
    """One feedback row as the admin listing sees it, with the rater's
    username and the ratings-only conversation snapshot."""

    username: str
    snapshot: dict[str, Any] | None


class FeedbackListResponse(BaseModel):
    data: list[FeedbackAdminResponse]
    meta: ListMeta


class FeedbackFilterParams(FilteredListParams):
    """Pagination plus a lower time bound, one query-parameter model so
    FastAPI still explodes it into flat query params (it only does that for
    a lone Pydantic-model parameter, not one mixed with a bare sibling)."""

    after: datetime | None = None
