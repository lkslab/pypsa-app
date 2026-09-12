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
    ProjectMember,
    ProjectRole,
    Report,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
    Visibility,
)
from pypsa_app.backend.permissions import (
    can_access,
    can_modify,
    get_role_permissions,
    has_permission,
    is_admin,
    permission_names_for_role,
)
from pypsa_app.backend.policy import Access, effective_role


def user(
    role: UserRole = UserRole.MEMBER, status: UserStatus = UserStatus.ACTIVE
) -> User:
    u = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    u.id = uuid.uuid4()
    return u


def project(owner: User, visibility: Visibility = Visibility.PRIVATE) -> Project:
    # Bridge (Task 2): Project no longer carries its own Visibility, only the
    # boolean instance_visible ProjectScoped.effective_visibility maps back
    # onto PUBLIC/PRIVATE for the networks/runs still tested below.
    p = Project(
        user_id=owner.id, name="p", instance_visible=visibility == Visibility.PUBLIC
    )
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
        record_path=f"/tmp/{uuid.uuid4()}",
        visibility=visibility,
    )


def run(owner: User, visibility: Visibility = Visibility.PRIVATE) -> Run:
    return Run(
        id=uuid.uuid4(),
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


def test_admin_permission_set_is_exactly_the_four_names_member_is_empty() -> None:
    assert permission_names_for_role(UserRole.ADMIN) == sorted(
        p.value for p in Permission
    )
    assert permission_names_for_role(UserRole.MEMBER) == []
    assert get_role_permissions()[UserRole.MEMBER] == set()


def test_is_admin_reflects_role_not_status() -> None:
    admin = user(UserRole.ADMIN, UserStatus.DISABLED)
    plain = user(UserRole.MEMBER, UserStatus.ACTIVE)

    assert is_admin(admin)
    assert not is_admin(plain)


def test_only_admin_manages_everyone_s(admin) -> None:
    plain = user()

    assert has_permission(admin, Permission.USERS_MANAGE)
    assert not has_permission(plain, Permission.USERS_MANAGE)
    assert is_admin(admin)
    assert not is_admin(plain)


def test_a_plain_user_can_still_do_their_own_work(admin) -> None:
    plain = user()
    resource = network(plain)

    assert can_access(plain, resource)
    assert can_modify(plain, resource)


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

    assert resource.effective_visibility == Visibility.PRIVATE
    assert not can_access(stranger, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_a_public_project_shows_a_resource_that_is_private_on_its_own(
    make, owner, stranger
) -> None:
    resource = attach(
        make(owner, Visibility.PRIVATE), project(owner, Visibility.PUBLIC)
    )

    assert resource.effective_visibility == Visibility.PUBLIC
    assert can_access(stranger, resource)


@pytest.mark.parametrize("make", [network, run], ids=["network", "run"])
def test_detaching_reverts_to_the_resource_s_own_visibility(
    make, owner, stranger
) -> None:
    resource = attach(make(owner, Visibility.PUBLIC), project(owner))
    attach(resource, None)

    assert resource.visibility == Visibility.PUBLIC
    assert resource.effective_visibility == Visibility.PUBLIC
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

    assert resource.effective_visibility == Visibility.PRIVATE
    assert not can_access(stranger, resource)


def test_projects_carry_a_role_ladder_not_can_access(owner, stranger, admin) -> None:
    """A Project is no longer authorized through can_access/can_modify (Task 2):
    it isn't even in their type union anymore. policy.effective_role/satisfies
    is the replacement, exercised in full in test_policy.py; this just checks
    the two moved together rather than can_access silently starting to accept
    a Project again."""
    private, public = project(owner), project(owner, Visibility.PUBLIC)
    # create_project always adds this row; built by hand here since this
    # module's project() doesn't go through that service.
    private.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))

    assert effective_role(owner, private) == Access(
        role=ProjectRole.OWNER, via_admin=False
    )
    assert effective_role(stranger, private) == Access(role=None, via_admin=False)
    assert effective_role(stranger, public) == Access(
        role=ProjectRole.VIEWER, via_admin=False
    )
    assert effective_role(admin, private) == Access(
        role=ProjectRole.OWNER, via_admin=True
    )


def test_only_admin_manages_everyone_s_projects(admin) -> None:
    plain = user()

    assert not has_permission(plain, Permission.PROJECTS_MANAGE_ALL)
    assert has_permission(admin, Permission.PROJECTS_MANAGE_ALL)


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
