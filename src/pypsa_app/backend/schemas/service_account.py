"""Service account schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from pypsa_app.backend.schemas.backend import BackendResponse


class ServiceAccountCreate(BaseModel):
    """Request body for creating a service account."""

    name: str = Field(..., min_length=1, max_length=255)
    expires_at: datetime | None = None
    backend_ids: list[UUID] = Field(default_factory=list)


class ServiceAccountBackends(BaseModel):
    """Request body for replacing a service account's backend assignment."""

    backend_ids: list[UUID] = Field(default_factory=list)


class ServiceAccountCreatedResponse(BaseModel):
    """Returned once on creation. Carries the raw token, shown only here.

    `id` is the bot user's id.
    """

    id: UUID
    name: str
    token: str
    key_prefix: str
    expires_at: datetime | None


class ServiceAccountResponse(BaseModel):
    """A service account in the list. Never carries the token.

    `id` is the bot user's id; `key_prefix`, `last_used_at` and `expires_at`
    come from its single API key.
    """

    id: UUID
    name: str
    key_prefix: str
    last_used_at: datetime | None
    expires_at: datetime | None
    backends: list[BackendResponse]
