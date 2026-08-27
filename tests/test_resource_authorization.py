"""can_access and can_modify, the matrix every resource route is built on.

It had no tests at all, which is the wrong way round: this is the code that
decides whether one user can read another's work.
"""

import uuid

import pytest

from pypsa_app.backend.api.deps import can_read_report
from pypsa_app.backend.models import (
    Network,
    Permission,
    Project,
    Report,
    Run,
    RunStatus,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.permissions import (
    can_access,
    can_modify,
    effective_visibility,
    has_permission,
)


def user(role: UserRole = UserRole.USER) -> User:
    u = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    u.id = uuid.uuid4()
    return u


def project(owner: User, visibility: Visibility = Visibility.PRIVATE) -> Project:
    p = Project(user_id=owner.id, name="p", visibility=visibility)
    p.id = uuid.uuid4()
    return p


def attach(resource, proj: Project | None):
    """Put a resource in a project, the way the attach route will."""
    resource.project_id = proj.id if proj else None
    resource.project = proj
    return resource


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


def report(owner: User, *networks: Network) -> Report:
    r = Report(user_id=owner.id, name="r", content={})
    r.id = uuid.uuid4()
    r.networks = list(networks)
    return r


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_a_private_project_hides_a_resource_that_is_public_on_its_own(
    make, owner, stranger
) -> None:
    resource = attach(make(owner, Visibility.PUBLIC), project(owner))

    assert effective_visibility(resource) == Visibility.PRIVATE
    assert not can_access(stranger, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_a_public_project_shows_a_resource_that_is_private_on_its_own(
    make, owner, stranger
) -> None:
    resource = attach(
        make(owner, Visibility.PRIVATE), project(owner, Visibility.PUBLIC)
    )

    assert effective_visibility(resource) == Visibility.PUBLIC
    assert can_access(stranger, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_detaching_reverts_to_the_resource_s_own_visibility(
    make, owner, stranger
) -> None:
    resource = attach(make(owner, Visibility.PUBLIC), project(owner))
    attach(resource, None)

    assert resource.visibility == Visibility.PUBLIC
    assert effective_visibility(resource) == Visibility.PUBLIC
    assert can_access(stranger, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_a_private_project_is_no_barrier_to_its_owner_or_an_admin(
    make, owner, admin
) -> None:
    resource = attach(make(owner, Visibility.PRIVATE), project(owner))

    assert can_access(owner, resource)
    assert can_access(admin, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_an_unresolvable_project_fails_closed(make, owner, stranger) -> None:
    """project_id set but the row gone or unloaded must not fall back to public."""
    resource = make(owner, Visibility.PUBLIC)
    resource.project_id = uuid.uuid4()
    resource.project = None

    assert effective_visibility(resource) == Visibility.PRIVATE
    assert not can_access(stranger, resource)


def test_projects_carry_the_same_ladder_as_networks(owner, stranger, admin) -> None:
    private, public = project(owner), project(owner, Visibility.PUBLIC)

    assert can_access(owner, private)
    assert can_modify(owner, private)
    assert not can_access(stranger, private)
    assert can_access(stranger, public)
    assert not can_modify(stranger, public)
    assert can_access(admin, private)
    assert can_modify(admin, private)


def test_only_admin_manages_everyone_s_projects(admin) -> None:
    plain = user()

    assert has_permission(plain, Permission.PROJECTS_VIEW)
    assert has_permission(plain, Permission.PROJECTS_MODIFY)
    assert not has_permission(plain, Permission.PROJECTS_MANAGE_ALL)
    assert has_permission(admin, Permission.PROJECTS_MANAGE_ALL)
    assert not has_permission(user(UserRole.PENDING), Permission.PROJECTS_VIEW)


def test_a_report_in_a_public_project_is_readable_by_a_stranger(
    owner, stranger
) -> None:
    r = attach(
        report(owner, network(owner, Visibility.PRIVATE)),
        project(owner, Visibility.PUBLIC),
    )

    assert can_read_report(stranger, r)


def test_a_report_in_a_private_project_is_hidden_even_from_public_networks(
    owner, stranger, admin
) -> None:
    r = attach(report(owner, network(owner, Visibility.PUBLIC)), project(owner))

    assert not can_read_report(stranger, r)
    assert can_read_report(owner, r)
    assert can_read_report(admin, r)


def test_a_detached_report_goes_back_to_following_its_networks(owner, stranger) -> None:
    r = attach(report(owner, network(owner, Visibility.PUBLIC)), project(owner))
    attach(r, None)

    assert can_read_report(stranger, r)
    assert not can_read_report(stranger, report(owner, network(owner)))
