"""Version information endpoints"""

from typing import Annotated

import pypsa
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.version import (
    AuthCapabilities,
    SharingCapabilities,
    VersionResponse,
)
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.auth import login_capable_user_exists
from pypsa_app.backend.services.runtime_settings import password_login_enabled
from pypsa_app.backend.settings import settings

router = APIRouter()


def _auth_capabilities(db: Session) -> AuthCapabilities:
    """Report the auth surface. The user table is only read when auth is on."""
    if not settings.auth_enabled:
        return AuthCapabilities(
            enabled=False,
            registration_enabled=False,
            registration_approval=False,
            setup_required=False,
            password_login_enabled=True,
            oidc_enabled=False,
            oidc_provider_name=None,
        )
    pw_login_enabled = password_login_enabled(db)
    return AuthCapabilities(
        enabled=True,
        registration_enabled=settings.auth_registration_enabled,
        registration_approval=settings.auth_registration_approval,
        # An OIDC-only instance never bounces to /setup, but a used escape
        # hatch (password login back on, zero password users) correctly does.
        setup_required=pw_login_enabled and not login_capable_user_exists(db),
        password_login_enabled=pw_login_enabled,
        oidc_enabled=settings.oidc_enabled,
        oidc_provider_name=settings.oidc_provider_name
        if settings.oidc_enabled
        else None,
    )


def _sharing_capabilities() -> SharingCapabilities:
    """Local mode reports both false, a single-user instance has no one to
    share with; server mode mirrors the two settings."""
    if settings.is_local:
        return SharingCapabilities(instance_visible=False, member_lookup=False)
    return SharingCapabilities(
        instance_visible=settings.sharing_instance_visible_enabled,
        member_lookup=settings.sharing_member_lookup_enabled,
    )


@router.get("/")
def get_version(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> VersionResponse:
    """The single bootstrap payload the frontend branches on."""
    agent = agent_capability(db, user.id if user is not None else None)
    return VersionResponse(
        version=__version__,
        pypsa_version=pypsa.__version__,
        mode=settings.mode,
        auth_enabled=settings.auth_enabled,
        runs_enabled=settings.runs_enabled,
        agent=agent.state,
        agent_models=agent.models,
        auth=_auth_capabilities(db),
        sharing=_sharing_capabilities(),
        map_style_url=settings.map_style_url,
        map_style_url_dark=settings.map_style_url_dark,
    )
