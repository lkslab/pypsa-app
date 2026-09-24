"""Backend schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class BackendPublicResponse(BaseModel):
    """Backend info visible to regular users (no internal URL)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    is_active: bool


class BackendResponse(BackendPublicResponse):
    """Full backend info for admin endpoints."""

    url: str | None
    created_at: datetime
    updated_at: datetime | None = None
    allowlist_user_ids: list[uuid.UUID]


class BackendAllowlistUpdate(BaseModel):
    """Body replacing a backend's whole allowlist."""

    user_ids: list[uuid.UUID]
