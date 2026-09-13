"""Unit tests for the users service: list/stats/create/role/approve/reset/
disable/enable/delete.

Calls the service functions directly against a Session, migrated sqlite via
app_factory (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/test_admin_user_routes.py and tests/test_admin_authorization.py.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Network,
    Project,
    ProjectRole,
    Run,
    SnakedispatchBackend,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.schemas.auth import UserCreate
from pypsa_app.backend.services import users as users_service
from tests.helpers.users import add_member, add_project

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


def _system_admin(db: Session) -> User:
    return db.query(User).filter_by(username="system").one()


def _seed_backend(db: Session, name: str = "local") -> SnakedispatchBackend:
    backend = SnakedispatchBackend(name=name, url="http://backend.invalid")
    db.add(backend)
    db.commit()
    db.refresh(backend)
    return backend


def _params(filter_q: str | None = None) -> FilteredListParams:
    return FilteredListParams(filter_q=filter_q)


# --- list_users_page ----------------------------------------------------------


def test_list_users_page_returns_all_users_with_correct_total(db: Session) -> None:
    _seed_user(db, "alice", email="alice@example.com")
    _seed_user(db, "bob", email="bob@example.com")

    result = users_service.list_users_page(db, _params())

    assert result.meta.total == 3  # system + alice + bob
    assert {u.username for u in result.data} == {"system", "alice", "bob"}


def test_list_users_page_role_filter_narrows(db: Session) -> None:
    _seed_user(db, "root2", role=UserRole.ADMIN, email="r2@example.com")
    _seed_user(db, "alice", email="alice@example.com")

    result = users_service.list_users_page(
        db, _params('{"type": "in", "field": "role", "values": ["admin"]}')
    )

    assert {u.username for u in result.data} == {"system", "root2"}


def test_list_users_page_status_filter_narrows(db: Session) -> None:
    _seed_user(db, "pending-guy", status=UserStatus.PENDING, email="p@example.com")
    _seed_user(db, "alice", email="alice@example.com")

    result = users_service.list_users_page(
        db, _params('{"type": "in", "field": "status", "values": ["pending"]}')
    )

    assert [u.username for u in result.data] == ["pending-guy"]


def test_list_users_page_text_search_matches_username_and_email(db: Session) -> None:
    _seed_user(db, "alice", email="alice@findme.example.com")
    _seed_user(db, "findme-bob", email="bob@example.com")
    _seed_user(db, "carol", email="carol@example.com")

    result = users_service.list_users_page(
        db, _params('{"type": "text", "value": "findme"}')
    )

    assert {u.username for u in result.data} == {"alice", "findme-bob"}


# --- user_stats -----------------------------------------------------------------


def test_user_stats_with_no_activity_is_all_zero(db: Session) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")

    stats = users_service.user_stats(db, user)

    assert stats.networks_count == 0
    assert stats.runs_total == 0
    assert stats.runs_by_status == {}
    assert stats.runs_by_backend == {}
    assert stats.total_storage_bytes == 0
    assert stats.last_activity is None


def test_user_stats_with_a_run_and_a_network_reports_counts(db: Session) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")

    latest = datetime.now(UTC).replace(tzinfo=None)
    older = latest - timedelta(days=1)

    project = add_project(db, user)
    network = Network(
        user_id=user.id,
        project_id=project.id,
        filename="net.nc",
        record_path=f"/nonexistent/{uuid.uuid4()}",
        record_size=1024,
        created_at=older,
    )
    db.add(network)
    run = Run(
        id=uuid.uuid4(),
        user_id=user.id,
        project_id=project.id,
        workflow="https://example.com/wf.git",
        created_at=latest,
    )
    db.add(run)
    db.commit()

    stats = users_service.user_stats(db, user)

    assert stats.networks_count == 1
    assert stats.total_storage_bytes == 1024
    assert stats.runs_total == 1
    assert stats.runs_by_status == {"QUEUED": 1}
    assert user.last_login is None
    assert stats.last_activity == latest


# --- create_user ----------------------------------------------------------------


def test_create_user_duplicate_username_is_409(db: Session) -> None:
    actor = _system_admin(db)
    _seed_user(db, "taken", email="taken@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.create_user(
            db,
            UserCreate(
                username="taken", password=GOOD_PASSWORD, email="other@example.com"
            ),
            actor=actor,
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Username already taken"


def test_create_user_duplicate_email_is_409(db: Session) -> None:
    actor = _system_admin(db)
    _seed_user(db, "taken", email="dup@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.create_user(
            db,
            UserCreate(
                username="fresh", password=GOOD_PASSWORD, email="dup@example.com"
            ),
            actor=actor,
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Email already taken"


def test_create_user_succeeds_with_member_role_and_is_active(db: Session) -> None:
    actor = _system_admin(db)

    user = users_service.create_user(
        db,
        UserCreate(username="alice", password=GOOD_PASSWORD, email="alice@example.com"),
        actor=actor,
    )

    assert user.role == UserRole.MEMBER
    assert user.status == UserStatus.ACTIVE
    assert verify_password(GOOD_PASSWORD, user.password_hash)


def test_create_user_also_creates_their_personal_project(db: Session) -> None:
    actor = _system_admin(db)

    user = users_service.create_user(
        db,
        UserCreate(username="alice", password=GOOD_PASSWORD, email="alice@example.com"),
        actor=actor,
    )

    project = db.scalar(select(Project).where(Project.user_id == user.id))
    assert project is not None
    assert project.is_personal is True
    assert project.name == "Personal"


# --- update_role ------------------------------------------------------------


def test_update_role_demoting_the_sole_admin_raises_409(db: Session) -> None:
    admin = _system_admin(db)
    other = _seed_user(db, "alice", email="alice@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.update_role(db, admin, UserRole.MEMBER, actor=other)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Cannot demote the last admin"


def test_update_role_demoting_an_admin_with_a_spare_succeeds(db: Session) -> None:
    admin = _system_admin(db)
    other_admin = _seed_user(db, "root2", role=UserRole.ADMIN, email="r2@example.com")

    updated = users_service.update_role(db, other_admin, UserRole.MEMBER, actor=admin)

    assert updated.role == UserRole.MEMBER


def test_update_role_actor_demoting_self_raises_400(db: Session) -> None:
    admin = _system_admin(db)
    _seed_user(db, "root2", role=UserRole.ADMIN, email="r2@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.update_role(db, admin, UserRole.MEMBER, actor=admin)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Cannot remove your own admin role"


# --- approve_user -------------------------------------------------------------


def test_approve_user_on_non_pending_raises_400(db: Session) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.approve_user(db, user, actor=admin)

    assert exc_info.value.status_code == 400


def test_approve_user_on_pending_sets_active_and_keeps_role(db: Session) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "waiter", status=UserStatus.PENDING, email="w@example.com")

    approved = users_service.approve_user(db, user, actor=admin)

    assert approved.status == UserStatus.ACTIVE
    assert approved.role == UserRole.MEMBER


# --- reset_password -------------------------------------------------------------


def test_reset_password_changes_hash_and_revokes_sessions(
    db: Session, fake_session_store
) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")
    old_hash = user.password_hash
    session_id = fake_session_store.create_session(user.id)

    users_service.reset_password(db, user, "brand-new-secret", actor=admin)

    assert user.password_hash != old_hash
    assert verify_password("brand-new-secret", user.password_hash)
    assert fake_session_store.get_user_id(session_id) is None


def test_reset_password_commits_despite_a_transient_store_error(
    db: Session, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")

    def _raise(*args: object, **kwargs: object) -> int:
        raise OSError

    monkeypatch.setattr(fake_session_store, "delete_user_sessions", _raise)

    users_service.reset_password(db, user, "brand-new-secret", actor=admin)

    db.refresh(user)
    assert verify_password("brand-new-secret", user.password_hash)


# --- disable_user / enable_user ----------------------------------------------


def test_disable_user_sole_admin_raises_409(db: Session) -> None:
    admin = _system_admin(db)
    other = _seed_user(db, "alice", email="alice@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.disable_user(db, admin, actor=other)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Cannot disable the last admin"


def test_disable_user_self_raises_400(db: Session) -> None:
    _system_admin(db)
    other_admin = _seed_user(db, "root2", role=UserRole.ADMIN, email="r2@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.disable_user(db, other_admin, actor=other_admin)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Cannot disable your own account"


def test_disable_user_sets_disabled_and_revokes_sessions(
    db: Session, fake_session_store
) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")
    session_id = fake_session_store.create_session(user.id)

    disabled = users_service.disable_user(db, user, actor=admin)

    assert disabled.status == UserStatus.DISABLED
    assert fake_session_store.get_user_id(session_id) is None


def test_enable_user_on_non_disabled_raises_400(db: Session) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.enable_user(db, user, actor=admin)

    assert exc_info.value.status_code == 400


def test_enable_user_from_disabled_returns_to_active_with_role_unchanged(
    db: Session,
) -> None:
    admin = _system_admin(db)
    user = _seed_user(
        db, "alice", role=UserRole.ADMIN, status=UserStatus.DISABLED, email="a@e.com"
    )

    enabled = users_service.enable_user(db, user, actor=admin)

    assert enabled.status == UserStatus.ACTIVE
    assert enabled.role == UserRole.ADMIN


# --- delete_user -------------------------------------------------------------


def test_delete_user_self_raises_400(db: Session) -> None:
    admin = _system_admin(db)

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.delete_user(db, admin, actor=admin)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Cannot delete yourself"


def test_delete_user_removes_row_and_returns_username(db: Session) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")
    user_id = user.id

    username = users_service.delete_user(db, user, actor=admin)

    assert username == "alice"
    assert db.get(User, user_id) is None


def test_delete_user_takes_their_personal_project_with_them(db: Session) -> None:
    """sqlite only enforces ON DELETE CASCADE on ``projects.user_id`` once
    foreign_keys is pragma'd on per connection, hence the dance below."""
    admin = _system_admin(db)
    user = users_service.create_user(
        db,
        UserCreate(username="alice", password=GOOD_PASSWORD, email="a@example.com"),
        actor=admin,
    )
    personal = db.scalar(select(Project).where(Project.user_id == user.id))
    assert personal is not None
    personal_id, user_id, admin_id = personal.id, user.id, admin.id

    db.close()
    engine = db.get_bind()
    engine.dispose()
    event.listen(
        engine,
        "connect",
        lambda dbapi_conn, _rec: dbapi_conn.execute("PRAGMA foreign_keys=ON"),
    )

    users_service.delete_user(db, db.get(User, user_id), actor=db.get(User, admin_id))

    assert db.get(Project, personal_id) is None


def test_delete_user_sole_owner_of_two_projects_is_409_with_the_count(
    db: Session,
) -> None:
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")
    add_project(db, user, name="one")
    add_project(db, user, name="two")

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.delete_user(db, user, actor=admin)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "User still owns 2 project(s)"


def test_delete_user_who_created_a_shared_project_is_refused_even_with_a_co_owner(
    db: Session,
) -> None:
    """Creator ownership (projects.user_id) alone blocks the delete, since that
    FK cascades unconditionally and would destroy the project out from under
    any co-owner."""
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")
    project = add_project(db, user, name="shared")
    add_member(db, project, admin, ProjectRole.OWNER)

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.delete_user(db, user, actor=admin)

    assert exc_info.value.status_code == 409
    assert db.get(Project, project.id) is not None


def test_delete_user_co_owning_someone_elses_project_does_not_block_delete(
    db: Session,
) -> None:
    """user is neither the creator nor the sole owner here, so the delete
    leaves the project untouched."""
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")
    project = add_project(db, admin, name="shared")
    add_member(db, project, user, ProjectRole.OWNER)

    username = users_service.delete_user(db, user, actor=admin)

    assert username == "alice"
    assert db.get(Project, project.id) is not None


def test_delete_user_sole_owner_but_not_creator_is_409_and_project_survives(
    db: Session,
) -> None:
    """alice never created this project (that's admin's row), but she holds
    the only OWNER membership on it, so deleting her would leave it
    ownerless just as surely as if she'd created it."""
    admin = _system_admin(db)
    user = _seed_user(db, "alice", email="alice@example.com")
    project = Project(user_id=admin.id, name="shared", is_personal=False)
    db.add(project)
    db.commit()
    db.refresh(project)
    add_member(db, project, user, ProjectRole.OWNER)

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.delete_user(db, user, actor=admin)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "User still owns 1 project(s)"
    assert db.get(Project, project.id) is not None


# --- get_backend_or_raise / get_user_or_raise ----------------------------------


def test_get_backend_or_raise_returns_row(db: Session) -> None:
    backend = _seed_backend(db)

    assert users_service.get_backend_or_raise(db, backend.id) is backend


def test_get_backend_or_raise_unknown_id_is_404(db: Session) -> None:
    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.get_backend_or_raise(db, uuid.uuid4())

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Backend not found"


def test_get_user_or_raise_returns_row(db: Session) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")

    assert users_service.get_user_or_raise(db, user.id) is user


def test_get_user_or_raise_unknown_id_is_404(db: Session) -> None:
    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.get_user_or_raise(db, uuid.uuid4())

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "User not found"


# --- assign_backend / unassign_backend -----------------------------------------


def test_assign_backend_links_the_pair(db: Session) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")
    backend = _seed_backend(db)

    users_service.assign_backend(db, user, backend)

    db.refresh(user)
    assert backend in user.backends


def test_assign_backend_twice_raises_409(db: Session) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")
    backend = _seed_backend(db)
    users_service.assign_backend(db, user, backend)

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.assign_backend(db, user, backend)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "User already assigned to this backend"


def test_unassign_backend_never_assigned_raises_404(db: Session) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")
    backend = _seed_backend(db)

    with pytest.raises(users_service.UserAdminError) as exc_info:
        users_service.unassign_backend(db, user, backend)

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "User is not assigned to this backend"


def test_unassign_backend_on_linked_pair_removes_it(db: Session) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")
    backend = _seed_backend(db)
    users_service.assign_backend(db, user, backend)

    users_service.unassign_backend(db, user, backend)

    db.refresh(user)
    assert backend not in user.backends
