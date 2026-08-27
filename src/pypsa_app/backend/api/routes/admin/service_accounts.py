"""Admin service-account management.

A service account is a bot user plus exactly one API token. Created, listed and
revoked here; the token is returned once on creation and never again. Rotation
is delete plus recreate.
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from pypsa_app.backend.api.deps import get_db, require_permission
from pypsa_app.backend.auth.service_accounts import (
    create_service_account,
    resolve_backends,
)
from pypsa_app.backend.models import ApiKey, Permission, User, UserRole
from pypsa_app.backend.schemas.backend import BackendResponse
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.service_account import (
    ServiceAccountBackends,
    ServiceAccountCreate,
    ServiceAccountCreatedResponse,
    ServiceAccountResponse,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _get_bot_user(db: Session, account_id: UUID) -> User:
    """The bot user behind a service account, or 404."""
    user = db.get(User, account_id)
    if user is None or user.role != UserRole.BOT:
        raise HTTPException(404, "Service account not found")
    return user


@router.post(
    "/service-accounts",
    status_code=201,
)
def create_service_account_route(
    body: ServiceAccountCreate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],
) -> ServiceAccountCreatedResponse:
    """Create a service account and return its token, shown only here."""
    try:
        user, token = create_service_account(
            db, body.name, body.expires_at, body.backend_ids
        )
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(409, "Service account name already taken") from e

    logger.info("Service account created: %s by %s", user.username, admin.username)
    return ServiceAccountCreatedResponse(
        id=user.id,
        name=user.username,
        token=token,
        key_prefix=token[:8],
        expires_at=body.expires_at,
    )


@router.get("/service-accounts")
def list_service_accounts(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],
) -> list[ServiceAccountResponse]:
    """List service accounts. Never returns a token."""
    keys = db.scalars(
        select(ApiKey)
        .join(User, ApiKey.user_id == User.id)
        .where(User.role == UserRole.BOT)
        .order_by(ApiKey.created_at.desc())
        .options(selectinload(ApiKey.owner).selectinload(User.backends))
    ).all()
    return [
        ServiceAccountResponse(
            id=key.owner.id,
            name=key.owner.username,
            key_prefix=key.key_prefix,
            last_used_at=key.last_used_at,
            expires_at=key.expires_at,
            backends=[BackendResponse.model_validate(b) for b in key.owner.backends],
        )
        for key in keys
    ]


@router.put("/service-accounts/{account_id}/backends", status_code=204)
def replace_service_account_backends(
    account_id: UUID,
    body: ServiceAccountBackends,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],
) -> Response:
    """Replace a service account's backend assignment. 204 on success."""
    user = _get_bot_user(db, account_id)
    user.backends = resolve_backends(db, body.backend_ids)
    db.commit()
    return Response(status_code=204)


@router.delete("/service-accounts/{account_id}")
def delete_service_account(
    account_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],
) -> MessageResponse:
    """Delete a service account. The API key cascades via the FK."""
    user = _get_bot_user(db, account_id)
    name = user.username
    db.delete(user)
    db.commit()

    logger.info("Service account deleted: %s by %s", name, admin.username)
    return MessageResponse(message=f"Service account {name} deleted")
