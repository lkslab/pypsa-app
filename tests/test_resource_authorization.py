"""can_access and can_modify, the matrix every resource route is built on.

It had no tests at all, which is the wrong way round: this is the code that
decides whether one user can read another's work.
"""

import uuid

import pytest

from pypsa_app.backend.models import (
    Network,
    Permission,
    Run,
    RunStatus,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.permissions import can_access, can_modify, has_permission


def user(role: UserRole = UserRole.USER) -> User:
    u = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    u.id = uuid.uuid4()
    return u


def network(owner: User, visibility: Visibility = Visibility.PRIVATE) -> Network:
    return Network(
        user_id=owner.id,
        filename="n.nc",
        file_path=f"/tmp/{uuid.uuid4()}.nc",
        visibility=visibility,
    )


def run(owner: User, visibility: Visibility = Visibility.PRIVATE) -> Run:
    return Run(
        job_id=uuid.uuid4(),
        user_id=owner.id,
        workflow="w",
        status=RunStatus.COMPLETED,
        visibility=visibility,
    )


@pytest.fixture
def owner() -> User:
    return user()


@pytest.fixture
def stranger() -> User:
    return user()


@pytest.fixture
def admin() -> User:
    return user(UserRole.ADMIN)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_owner_may_read_and_modify_their_own(make, owner: User) -> None:
    resource = make(owner)

    assert can_access(owner, resource)
    assert can_modify(owner, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_stranger_may_not_touch_a_private_one(make, owner, stranger) -> None:
    resource = make(owner, Visibility.PRIVATE)

    assert not can_access(stranger, resource)
    assert not can_modify(stranger, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_public_is_readable_by_anyone_but_writable_by_its_owner(
    make, owner, stranger
) -> None:
    resource = make(owner, Visibility.PUBLIC)

    assert can_access(stranger, resource)
    assert not can_modify(stranger, resource)
    assert can_modify(owner, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
@pytest.mark.parametrize(
    "visibility", [Visibility.PRIVATE, Visibility.PUBLIC], ids=["private", "public"]
)
def test_admin_may_touch_anyone_s(make, visibility, owner, admin) -> None:
    resource = make(owner, visibility)

    assert can_access(admin, resource)
    assert can_modify(admin, resource)


def test_bot_is_a_normal_user_for_ownership(owner) -> None:
    bot = user(UserRole.BOT)
    assert not can_access(bot, network(owner, Visibility.PRIVATE))
    assert can_access(bot, network(owner, Visibility.PUBLIC))


def test_pending_user_holds_no_permissions() -> None:
    pending = user(UserRole.PENDING)

    assert not has_permission(pending, Permission.NETWORKS_VIEW)
    assert not has_permission(pending, Permission.NETWORKS_MODIFY)
    assert not has_permission(pending, Permission.RUNS_VIEW)


def test_only_admin_manages_everyone_s(admin) -> None:
    plain = user()

    assert has_permission(admin, Permission.NETWORKS_MANAGE_ALL)
    assert has_permission(admin, Permission.RUNS_MANAGE_ALL)
    assert has_permission(admin, Permission.USERS_MANAGE)
    assert not has_permission(plain, Permission.NETWORKS_MANAGE_ALL)
    assert not has_permission(plain, Permission.RUNS_MANAGE_ALL)
    assert not has_permission(plain, Permission.USERS_MANAGE)


def test_a_plain_user_can_still_do_their_own_work(admin) -> None:
    plain = user()

    assert has_permission(plain, Permission.NETWORKS_VIEW)
    assert has_permission(plain, Permission.NETWORKS_MODIFY)
    assert has_permission(plain, Permission.RUNS_VIEW)
    assert has_permission(plain, Permission.RUNS_MODIFY)
