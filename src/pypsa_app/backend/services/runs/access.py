"""Which compute backends a user may run on, and which one a run request picks.

A leaf next to ``dispatch.py``: it imports no flow or task module, so the
turn payload builder can list a user's backends without pulling in dispatch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import selectinload

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import ComputeBackendRow, User, backend_allowlist
from pypsa_app.backend.permissions import is_admin
from pypsa_app.backend.schemas.backend import BackendPublicResponse, BackendResponse
from pypsa_app.backend.services.runs.backend_registry import is_local_backend

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session


class RunRequestError(DomainError):
    """A run request was refused before dispatch. Status is per refusal."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


def backend_response(row: ComputeBackendRow) -> BackendResponse:
    """A backend row as the admin API reports it."""
    return BackendResponse.model_validate(row)


def admin_backends(db: Session) -> list[BackendResponse]:
    """Every registered compute backend by name, allowlists loaded."""
    rows = db.scalars(
        select(ComputeBackendRow)
        .options(selectinload(ComputeBackendRow.allowlist_users))
        .order_by(ComputeBackendRow.name)
    )
    return [backend_response(row) for row in rows]


def user_backends(db: Session, user: User) -> list[BackendPublicResponse]:
    """The backends ``user`` may run on, as the API reports them."""
    return [
        BackendPublicResponse.model_validate(row) for row in get_user_backends(user, db)
    ]


def get_user_backends(user: User, db: Session) -> Sequence[ComputeBackendRow]:
    """Return active backends available to the user.

    An admin gets every active backend. A member gets every active backend
    with no allowlist rows at all (open to everyone) plus every active
    backend with a row naming them: a backend is restricted exactly when it
    has at least one allowlist row.
    """
    if is_admin(user):
        return db.scalars(
            select(ComputeBackendRow)
            .where(ComputeBackendRow.is_active.is_(True))
            .order_by(ComputeBackendRow.name)
        ).all()

    is_restricted = exists(
        select(backend_allowlist.c.backend_id).where(
            backend_allowlist.c.backend_id == ComputeBackendRow.id
        )
    )
    is_allowlisted_for_user = exists(
        select(backend_allowlist.c.backend_id).where(
            backend_allowlist.c.backend_id == ComputeBackendRow.id,
            backend_allowlist.c.user_id == user.id,
        )
    )
    return db.scalars(
        select(ComputeBackendRow)
        .where(
            ComputeBackendRow.is_active.is_(True),
            or_(~is_restricted, is_allowlisted_for_user),
        )
        .order_by(ComputeBackendRow.name)
    ).all()


def default_backend(
    available: Sequence[ComputeBackendRow],
) -> ComputeBackendRow | None:
    """The backend a run lands on when the request names none.

    The one the backends file marks `default: true` when the user may run on
    it, else the only one when there is one, else the local sentinel. A
    choice among several non-local backends has no default.
    """
    flagged = next((b for b in available if b.is_default), None)
    if flagged is not None:
        return flagged
    if len(available) == 1:
        return available[0]
    return next((b for b in available if is_local_backend(b)), None)


def select_backend(
    available: Sequence[ComputeBackendRow],
    *,
    backend_id: uuid.UUID | None = None,
    name: str | None = None,
) -> ComputeBackendRow:
    """Pick the requested backend out of ``available``, or the default.

    ``backend_id`` is the human route's pick, ``name`` the assistant's. One
    that ``available`` does not hold is refused as inaccessible, whether it
    exists for someone else or not at all.
    """
    if backend_id is not None and name is not None:
        msg = "pass backend_id or name, not both"
        raise ValueError(msg)
    if not available:
        raise RunRequestError(503, "No execution backends available")

    if backend_id is not None or name is not None:
        backend = next(
            (
                b
                for b in available
                if (b.id == backend_id if backend_id is not None else b.name == name)
            ),
            None,
        )
        if backend is None:
            raise RunRequestError(403, "You don't have access to the requested backend")
        return backend

    backend = default_backend(available)
    if backend is None:
        raise RunRequestError(
            400, "A backend is required when multiple backends are available"
        )
    return backend


__all__ = [
    "RunRequestError",
    "admin_backends",
    "backend_response",
    "default_backend",
    "get_user_backends",
    "select_backend",
    "user_backends",
]
