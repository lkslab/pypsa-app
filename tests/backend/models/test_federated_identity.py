"""Unit tests for the FederatedIdentity model, uniqueness and cascade delete.

Calls the ORM directly against a migrated sqlite via app_factory, matching
the pattern in tests/backend/services/accounts/test_auth_service.py.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import FederatedIdentity, User, UserRole, UserStatus


@pytest.fixture
def db(app_factory) -> Iterator[Session]:
    """A migrated sqlite session. app_factory seeds a password-less system admin."""
    app_factory()
    with new_session() as session:
        yield session


def _seed_user(db: Session, username: str) -> User:
    user = User(username=username, role=UserRole.MEMBER, status=UserStatus.ACTIVE)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_duplicate_issuer_subject_raises_integrity_error(db: Session) -> None:
    user_a = _seed_user(db, "alice")
    user_b = _seed_user(db, "bob")

    db.add(
        FederatedIdentity(
            user_id=user_a.id,
            issuer="https://idp.example.org",
            subject="sub-1",
        )
    )
    db.commit()

    db.add(
        FederatedIdentity(
            user_id=user_b.id,
            issuer="https://idp.example.org",
            subject="sub-1",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()


def test_same_subject_different_issuer_is_allowed(db: Session) -> None:
    user = _seed_user(db, "carol")

    db.add(
        FederatedIdentity(
            user_id=user.id,
            issuer="https://idp-one.example.org",
            subject="sub-1",
        )
    )
    db.add(
        FederatedIdentity(
            user_id=user.id,
            issuer="https://idp-two.example.org",
            subject="sub-1",
        )
    )
    db.commit()  # no raise


def test_user_delete_cascades_the_identity_row(db: Session) -> None:
    """No relationship carries this, it exercises the schema's ON DELETE CASCADE."""
    user = _seed_user(db, "dave")
    identity = FederatedIdentity(
        user_id=user.id,
        issuer="https://idp.example.org",
        subject="sub-2",
    )
    db.add(identity)
    db.commit()
    identity_id, user_id = identity.id, user.id

    db.delete(db.get(User, user_id))
    db.commit()

    assert db.get(FederatedIdentity, identity_id) is None
