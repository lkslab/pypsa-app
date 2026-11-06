"""Fixtures for the black-box integration suite.

Nothing here touches the app in-process. Every assertion goes to the compose
stack over HTTP, through the same public endpoints a browser uses, and the stack
is assumed to be already running (`make test-stack-up`). Nothing here manages it.
The app package is still imported on the host, by the `tests/conftest.py` this
one sits under. The two per-test overrides at the bottom keep that from doing
anything. Its session-scoped `_no_developer_dotenv` still runs, harmlessly,
since nothing here constructs `Settings`.

Everything collected under this directory is marked ``integration`` by the
hook at the bottom, and the ini ``addopts`` deselects that marker, so a plain
``uv run pytest`` skips the suite. ``pytest tests/integration -m integration``
re-selects it, because a command-line ``-m`` overrides the ini one.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.integration.helpers import (
    BOOTSTRAP_USER,
    REQUEST_TIMEOUT,
    is_sandboxed,
    stack_health,
)

DEFAULT_BASE_URL = "http://localhost:8000"


_STACK_HINT = "Start it with `make test-stack-up`."


@pytest.fixture(scope="session")
def base_url() -> str:
    """Where the stack under test answers, overridable for a remote stack."""
    return os.environ.get("PYPSA_APP_TEST_URL", DEFAULT_BASE_URL).rstrip("/")


@pytest.fixture(scope="session")
def _stack_is_up(base_url: str) -> None:
    """Fail the first integration test loudly instead of every request timing out."""
    try:
        response = httpx.get(f"{base_url}/health", timeout=REQUEST_TIMEOUT)
    except httpx.HTTPError as exc:
        pytest.fail(f"stack not reachable at {base_url}: {exc}. {_STACK_HINT}")
    if response.status_code != 200:
        pytest.fail(
            f"GET {base_url}/health answered {response.status_code}, "
            f"not 200. {_STACK_HINT}"
        )


def _new_client(base_url: str) -> httpx.Client:
    return httpx.Client(
        base_url=base_url,
        headers={"Accept": "application/json"},
        timeout=REQUEST_TIMEOUT,
        follow_redirects=True,
    )


def _authenticate(client: httpx.Client) -> None:
    """Bootstrap the first admin, or sign in when the stack already has one.

    A warm stack (a re-run, or one the e2e suite already touched) answers 409 to
    setup, which is the expected path rather than an error.
    """
    setup = client.post("/api/v1/auth/setup", json=BOOTSTRAP_USER)
    if setup.status_code == 201:
        return
    if setup.status_code != 409:
        pytest.fail(
            f"POST /api/v1/auth/setup answered {setup.status_code}: {setup.text[:500]}"
        )

    login = client.post(
        "/api/v1/auth/login",
        json={
            "identifier": BOOTSTRAP_USER["username"],
            "password": BOOTSTRAP_USER["password"],
        },
    )
    if login.status_code != 200:
        pytest.fail(
            "the stack is already set up but the shared test admin "
            f"{BOOTSTRAP_USER['username']!r} cannot sign in: "
            f"POST /api/v1/auth/login answered {login.status_code}: "
            f"{login.text[:500]}. The stack was bootstrapped with different "
            "credentials -- reset it with `make test-stack-down && "
            "make test-stack-up`."
        )


@pytest.fixture(scope="session")
def api(base_url: str, _stack_is_up: None) -> Iterator[httpx.Client]:
    """An admin-authenticated client. The session cookie rides in its cookie jar."""
    with _new_client(base_url) as client:
        _authenticate(client)
        yield client


@pytest.fixture
def anon(base_url: str, _stack_is_up: None) -> Iterator[httpx.Client]:
    """An unauthenticated client, for asserting what the API refuses."""
    with _new_client(base_url) as client:
        yield client


@pytest.fixture
def member(api: httpx.Client, base_url: str) -> Iterator[httpx.Client]:
    """A second, approved, non-admin user with their own authenticated client.

    Registered and approved by hand since there is no membership-management
    endpoint yet, this is the only way the suite gets a second identity. Good
    for non-member access checks, not for membership in a project the `api`
    admin owns. Left on the stack afterward.
    """
    suffix = uuid4().hex[:8]
    credentials = {
        "username": f"member-{suffix}",
        "email": f"member-{suffix}@example.com",
        "password": "throwaway-account-password",
    }
    with _new_client(base_url) as client:
        registered = client.post("/api/v1/auth/register", json=credentials)
        if registered.status_code != 201:
            pytest.fail(
                f"POST /api/v1/auth/register answered {registered.status_code}: "
                f"{registered.text[:500]}"
            )
        user_id = registered.json()["id"]

        approved = api.post(f"/api/v1/admin/users/{user_id}/approve")
        if approved.status_code != 200:
            pytest.fail(
                f"POST /api/v1/admin/users/{user_id}/approve answered "
                f"{approved.status_code}: {approved.text[:500]}"
            )

        login = client.post(
            "/api/v1/auth/login",
            json={
                "identifier": credentials["username"],
                "password": credentials["password"],
            },
        )
        if login.status_code != 200:
            pytest.fail(
                f"POST /api/v1/auth/login answered {login.status_code}: "
                f"{login.text[:500]}"
            )
        yield client


@pytest.fixture
def project(api: httpx.Client) -> Iterator[dict[str, Any]]:
    """A throwaway project, uniquely named so re-runs never collide."""
    response = api.post("/api/v1/projects/", json={"name": f"it-{uuid4().hex[:8]}"})
    if response.status_code != 201:
        pytest.fail(
            f"POST /api/v1/projects/ answered {response.status_code}: "
            f"{response.text[:500]}"
        )
    created = response.json()

    yield created

    # Teardown is best effort: a test may already have deleted the project, and
    # a failed cleanup must not mask the failure that caused it.
    try:
        api.delete(f"/api/v1/projects/{created['id']}")
    except httpx.HTTPError:
        pass


@pytest.fixture(scope="session")
def local_backend_id(api: httpx.Client) -> str:
    """The id of the `local` backend every run in the suite uses.

    The app registers this sentinel itself (settings.py's `RUN_*` fields),
    ahead of whatever `compose/backends.yaml` declares, so it is present on
    every stack shape this suite runs against.
    """
    response = api.get("/api/v1/runs/backends")
    assert response.status_code == 200, response.text
    backends = response.json()
    local = next((b for b in backends if b["name"] == "local"), None)
    assert local is not None, (
        f"no backend named 'local' among {[b['name'] for b in backends]}"
    )
    return str(local["id"])


def _slurm_backend_id(api: httpx.Client, name: str) -> str:
    """The id of the named slurm compute backend, skipping or failing when absent.

    A no-op skip when the stack under test was booted without `STACK=slurm`
    (`STACK=slurm make test-stack-up` boots it, `STACK=slurm make test-integration`
    runs against it), unless `PYPSA_APP_TEST_REQUIRE_SLURM=1` says
    that absence is itself a failure, mirroring `sandboxed_stack`'s shape and the
    `Integration (KVM)` job's use of `PYPSA_APP_TEST_REQUIRE_SANDBOX`.
    """
    response = api.get("/api/v1/runs/backends")
    assert response.status_code == 200, response.text
    backends = response.json()
    found = next((b for b in backends if b["name"] == name), None)
    if found is None:
        if os.environ.get("PYPSA_APP_TEST_REQUIRE_SLURM") == "1":
            pytest.fail(f"stack has no {name} backend")
        pytest.skip(
            f"stack has no {name} backend; "
            "set PYPSA_APP_TEST_REQUIRE_SLURM=1 to require it"
        )
    return str(found["id"])


@pytest.fixture(scope="session")
def slurm_backend_id(api: httpx.Client) -> str:
    """The id of the `slurm` compute backend, present only on a `STACK=slurm` stack."""
    return _slurm_backend_id(api, "slurm")


@pytest.fixture(scope="session")
def slurm_noprofile_backend_id(api: httpx.Client) -> str:
    """The id of `slurm-noprofile`, the slurm backend naming a missing profile."""
    return _slurm_backend_id(api, "slurm-noprofile")


@pytest.fixture(scope="session")
def sandboxed_stack(api: httpx.Client) -> None:
    """Gate the sandbox-only tests on a microvm stack.

    A no-op when the stack under test is sandboxed. Otherwise it skips the
    dependent tests, unless `PYPSA_APP_TEST_REQUIRE_SANDBOX=1` says a
    non-sandboxed stack is itself a failure, the intended contract for the
    `Integration (KVM)` CI job (`checks.yaml`), which sets it so a
    silently-unsandboxed run does not pass green.
    """
    if is_sandboxed(stack_health(api)):
        return
    if os.environ.get("PYPSA_APP_TEST_REQUIRE_SANDBOX") == "1":
        pytest.fail("stack is not sandboxed")
    pytest.skip(
        "stack is not sandboxed; set PYPSA_APP_TEST_REQUIRE_SANDBOX=1 to require it"
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test under this directory `integration`.

    Conftest hooks run before the builtin marker plugin deselects on `-m`, so
    the ini `addopts` sees these marks and drops the suite from a plain run.
    """
    here = Path(__file__).parent
    for item in items:
        path = getattr(item, "path", None)
        if path is not None and Path(path).is_relative_to(here):
            item.add_marker(pytest.mark.integration)
