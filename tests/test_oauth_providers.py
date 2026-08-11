"""The OAuth provider layer, without a live OAuth server.

Settings drives which providers are enabled and enforces the credential pair;
the provider module maps a GitHub response to a canonical identity and turns
that identity into a User, where the role rules are security-relevant.
"""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.providers import (
    CanonicalOAuthUser,
    _fetch_github_user,
    build_oauth_clients,
    get_oauth_client,
    login_or_register_oauth_user,
)
from pypsa_app.backend.models import User, UserOAuthProvider, UserRole
from pypsa_app.backend.settings import Settings

# Auth is refused on SQLite, so the enabled-provider settings name a postgres
# URL. Nothing connects: only the validators and properties are exercised.
POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
SECRET = "a-secret-long-enough-to-satisfy-the-validator"


def _canonical(provider_id: str = "42", username: str = "octocat") -> CanonicalOAuthUser:
    return CanonicalOAuthUser(
        provider_id=provider_id,
        username=username,
        email=f"{username}@example.com",
        avatar_url=None,
    )


# --- settings: enabled providers + credential pair -----------------------


def test_enabled_oauth_providers_lists_github_when_configured() -> None:
    settings = Settings(
        database_url=POSTGRES_URL,
        session_secret_key=SECRET,
        auth_github_client_id="id",
        auth_github_client_secret="secret",
    )

    assert settings.enabled_oauth_providers == ["github"]
    assert settings.auth_oauth_enabled is True


def test_no_providers_enabled_by_default() -> None:
    assert Settings().enabled_oauth_providers == []


def test_half_a_credential_pair_is_rejected() -> None:
    with pytest.raises(ValidationError, match="must both be set or unset"):
        Settings(
            database_url=POSTGRES_URL,
            session_secret_key=SECRET,
            auth_github_client_id="id",
        )


# --- client registry lookup ----------------------------------------------


def test_lookup_of_an_unregistered_provider_raises() -> None:
    with pytest.raises(RuntimeError, match="never registered"):
        get_oauth_client("gitlab")


def test_build_registers_the_enabled_provider() -> None:
    settings = Settings(
        database_url=POSTGRES_URL,
        session_secret_key=SECRET,
        auth_github_client_id="id",
        auth_github_client_secret="secret",
    )

    build_oauth_clients(settings)

    assert get_oauth_client("github") is not None


# --- github response mapping ---------------------------------------------


def test_fetch_github_user_picks_the_primary_email() -> None:
    client = Mock()
    user_resp = Mock()
    user_resp.json.return_value = {
        "id": 7,
        "login": "octocat",
        "avatar_url": "http://img/a.png",
    }
    emails_resp = Mock()
    emails_resp.json.return_value = [
        {"email": "secondary@example.com", "primary": False},
        {"email": "primary@example.com", "primary": True},
    ]
    client.get = AsyncMock(side_effect=[user_resp, emails_resp])

    canonical = asyncio.run(_fetch_github_user(client, {"access_token": "t"}))

    assert canonical.provider_id == "7"
    assert canonical.username == "octocat"
    assert canonical.email == "primary@example.com"
    assert canonical.avatar_url == "http://img/a.png"


# --- login_or_register_oauth_user ----------------------------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def test_first_user_ever_is_promoted_to_admin(app: FastAPI, db: Session) -> None:
    # The app fixture seeds a system admin; clear it to hit the empty-table branch.
    for existing in db.scalars(select(User)).all():
        db.delete(existing)
    db.commit()

    user = login_or_register_oauth_user(db, provider="github", canonical=_canonical())
    db.commit()

    assert user.role == UserRole.ADMIN


def test_later_users_land_in_pending(app: FastAPI, db: Session) -> None:
    user = login_or_register_oauth_user(db, provider="github", canonical=_canonical())
    db.commit()

    assert user.role == UserRole.PENDING
    link = db.scalars(
        select(UserOAuthProvider).where(UserOAuthProvider.provider == "github")
    ).first()
    assert link is not None
    assert link.user_id == user.id


def test_returning_user_logs_in_without_a_new_row(app: FastAPI, db: Session) -> None:
    first = login_or_register_oauth_user(db, provider="github", canonical=_canonical())
    db.commit()
    first_id = first.id

    again = login_or_register_oauth_user(db, provider="github", canonical=_canonical())
    db.commit()

    assert again.id == first_id
    octocats = db.scalars(select(User).where(User.username == "octocat")).all()
    assert len(octocats) == 1
