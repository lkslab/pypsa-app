"""Unit tests for the auth service: setup, register, login, sign-out, password change.

Calls the service functions directly against a Session, migrated sqlite via
app_factory (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/test_auth_routes.py.
"""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.auth import LoginRequest, RegisterRequest, SetupRequest
from pypsa_app.backend.services import auth as auth_service

GOOD_PASSWORD = "correct-horse"


@pytest.fixture
def db(app_factory) -> Iterator[Session]:
    """A migrated sqlite session. app_factory seeds a password-less system admin."""
    app_factory()
    with new_session() as session:
        yield session


def _seed_user(
    db: Session,
    username: str,
    *,
    password: str | None = GOOD_PASSWORD,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
    email: str | None = None,
) -> User:
    user = User(
        username=username,
        email=email,
        password_hash=hash_password(password) if password else None,
        role=role,
        status=status,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _owned_project(db: Session, user: User) -> Project | None:
    """The project ``user`` holds an OWNER membership on, ownership having
    moved to ``project_members`` rather than a column on ``Project``."""
    return db.scalar(
        select(Project)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(
            ProjectMember.user_id == user.id, ProjectMember.role == ProjectRole.OWNER
        )
    )


# --- setup --------------------------------------------------------------------


def test_setup_creates_an_admin_with_a_hash(db: Session) -> None:
    user = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

    assert user.role == UserRole.ADMIN
    assert user.status == UserStatus.ACTIVE
    assert user.password_hash is not None
    assert verify_password(GOOD_PASSWORD, user.password_hash)


def test_setup_also_creates_a_personal_project(db: Session) -> None:
    user = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

    project = _owned_project(db, user)
    assert project is not None
    assert project.is_personal is True


def test_second_setup_conflicts(db: Session) -> None:
    auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.setup(
            db,
            SetupRequest(
                username="root2", email="root2@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 409


def test_setup_succeeds_when_only_the_system_user_exists(db: Session) -> None:
    """The password-less system row app_factory seeds must not count."""
    assert auth_service.login_capable_user_exists(db) is False

    user = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

    assert user.role == UserRole.ADMIN


# --- register -------------------------------------------------------------------


def test_register_disabled_raises_403(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "auth_registration_enabled", False)

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.register(
            db,
            RegisterRequest(
                username="newbie", email="n@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 403


def test_register_enabled_creates_a_pending_user_when_approval_is_on(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings_module.settings, "auth_registration_approval", True)

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.user.status == UserStatus.PENDING
    assert result.user.role == UserRole.MEMBER
    # A pending account still gets a personal project.
    project = _owned_project(db, result.user)
    assert project is not None
    assert project.is_personal is True


def test_register_creates_an_active_user_when_approval_is_off(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings_module.settings, "auth_registration_approval", False)

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.user.status == UserStatus.ACTIVE
    assert result.admin_emails == []


def test_register_duplicate_username_is_409(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "auth_registration_enabled", True)
    _seed_user(db, "taken", email="taken@example.com")

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.register(
            db,
            RegisterRequest(
                username="taken", email="other@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 409


def test_register_duplicate_email_is_409(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "auth_registration_enabled", True)
    _seed_user(db, "taken", email="dup@example.com")

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.register(
            db,
            RegisterRequest(
                username="fresh", email="dup@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 409


def test_register_returns_admin_emails_string_only(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "auth_registration_enabled", True)
    _seed_user(db, "boss", role=UserRole.ADMIN, email="boss@example.com")
    _seed_user(db, "mute-admin", role=UserRole.ADMIN, email=None)

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.admin_emails == ["boss@example.com"]


def test_register_with_no_admin_emails_is_empty(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seeded system admin has no email, so no admins have one here."""
    monkeypatch.setattr(settings_module.settings, "auth_registration_enabled", True)

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.admin_emails == []


# --- login ------------------------------------------------------------------


def test_login_by_username(db: Session) -> None:
    _seed_user(db, "alice", email="alice@example.com")

    user = auth_service.login(
        db, LoginRequest(identifier="alice", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"
    assert user.last_login is not None


def test_login_by_email(db: Session) -> None:
    _seed_user(db, "alice", email="alice@example.com")

    user = auth_service.login(
        db, LoginRequest(identifier="alice@example.com", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"
    assert user.last_login is not None


def test_login_unknown_and_wrong_password_are_identical(db: Session) -> None:
    _seed_user(db, "alice", email="alice@example.com")

    with pytest.raises(auth_service.AuthError) as wrong_exc:
        auth_service.login(db, LoginRequest(identifier="alice", password="nope"))
    with pytest.raises(auth_service.AuthError) as missing_exc:
        auth_service.login(db, LoginRequest(identifier="ghost", password=GOOD_PASSWORD))

    assert wrong_exc.value.status_code == missing_exc.value.status_code == 401
    assert wrong_exc.value.detail == missing_exc.value.detail


def test_login_pending_with_correct_password_is_403_pending(db: Session) -> None:
    _seed_user(db, "waiter", status=UserStatus.PENDING, email="w@example.com")

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.login(
            db, LoginRequest(identifier="waiter", password=GOOD_PASSWORD)
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "pending"


def test_login_pending_with_wrong_password_is_401(db: Session) -> None:
    _seed_user(db, "waiter", status=UserStatus.PENDING, email="w@example.com")

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.login(db, LoginRequest(identifier="waiter", password="nope"))

    assert exc_info.value.status_code == 401


def test_login_disabled_with_correct_password_is_403_disabled(db: Session) -> None:
    _seed_user(db, "outcast", status=UserStatus.DISABLED, email="o@example.com")

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.login(
            db, LoginRequest(identifier="outcast", password=GOOD_PASSWORD)
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "disabled"


def test_login_disabled_with_wrong_password_is_401(db: Session) -> None:
    _seed_user(db, "outcast", status=UserStatus.DISABLED, email="o@example.com")

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.login(db, LoginRequest(identifier="outcast", password="nope"))

    assert exc_info.value.status_code == 401


# --- change_password ---------------------------------------------------------


def test_change_password_wrong_current_raises_403_and_keeps_hash(
    db: Session,
) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")
    old_hash = user.password_hash

    with pytest.raises(auth_service.AuthError) as exc_info:
        auth_service.change_password(
            db, user, "wrong", "brand-new-secret", keep_session_id=None
        )

    assert exc_info.value.status_code == 403
    assert user.password_hash == old_hash


def test_change_password_revokes_every_session_except_kept(
    db: Session, fake_session_store
) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")
    other_session = fake_session_store.create_session(user.id)
    kept_session = fake_session_store.create_session(user.id)

    auth_service.change_password(
        db,
        user,
        GOOD_PASSWORD,
        "brand-new-secret",
        keep_session_id=kept_session,
    )

    assert fake_session_store.get_user_id(other_session) is None
    assert fake_session_store.get_user_id(kept_session) == user.id


def test_change_password_commits_despite_a_transient_store_error(
    db: Session, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")

    def _raise(*args: object, **kwargs: object) -> int:
        raise OSError

    monkeypatch.setattr(fake_session_store, "delete_user_sessions", _raise)

    auth_service.change_password(
        db, user, GOOD_PASSWORD, "brand-new-secret", keep_session_id=None
    )

    db.refresh(user)
    assert verify_password("brand-new-secret", user.password_hash)


# --- sign_out -----------------------------------------------------------------


def test_sign_out_with_no_session_is_a_noop(fake_session_store) -> None:
    session_id = fake_session_store.create_session(uuid.uuid4())

    auth_service.sign_out(None)

    assert fake_session_store.get_user_id(session_id) is not None


def test_sign_out_removes_the_session(fake_session_store) -> None:
    session_id = fake_session_store.create_session(uuid.uuid4())

    auth_service.sign_out(session_id)

    assert fake_session_store.get_user_id(session_id) is None
