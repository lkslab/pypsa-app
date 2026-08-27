"""Service accounts: bot users and their API keys.

A service account is one bot-role user plus exactly one API token. Issuance and
key hashing live here, kept out of authenticate so identity resolution and
credential storage stop sharing a module.
"""

import hashlib
import secrets
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.models import ApiKey, SnakedispatchBackend, User, UserRole


def hash_api_key(token: str) -> str:
    """SHA-256 hash of a raw API key token."""
    return hashlib.sha256(token.encode()).hexdigest()


def resolve_backends(
    db: Session, backend_ids: list[UUID]
) -> list[SnakedispatchBackend]:
    """Load backends by id. 404 if any is missing."""
    backends = []
    for backend_id in backend_ids:
        backend = db.get(SnakedispatchBackend, backend_id)
        if backend is None:
            raise HTTPException(404, f"Backend {backend_id} not found")
        backends.append(backend)
    return backends


def create_service_account(
    db: Session,
    name: str,
    expires_at: datetime | None,
    backend_ids: list[UUID],
) -> tuple[User, str]:
    """Create a bot user with one API key and its backend assignments.

    Returns the user and the raw token. The token is shown once and never
    stored. Raises IntegrityError on a duplicate name (surfaced as 409) and 404
    on an unknown backend.
    """
    backends = resolve_backends(db, backend_ids)

    raw_token = secrets.token_urlsafe(32)
    user = User(username=name, role=UserRole.BOT, backends=backends)
    api_key = ApiKey(
        name=name,
        key_hash=hash_api_key(raw_token),
        key_prefix=raw_token[:8],
        expires_at=expires_at,
        owner=user,
    )
    db.add(user)
    db.add(api_key)
    db.commit()
    db.refresh(user)
    return user, raw_token
