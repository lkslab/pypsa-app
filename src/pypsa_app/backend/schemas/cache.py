"""Cache response schemas"""

from pydantic import BaseModel

from pypsa_app.backend.schemas.common import MessageResponse


class RedisStatsResponse(BaseModel):
    available: bool
    total_keys: int
    keys_by_type: dict[str, int]
    memory_used: str | None = None


class ClearCacheResponse(MessageResponse):
    deleted_keys: int
