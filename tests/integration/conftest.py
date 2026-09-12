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
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

DEFAULT_BASE_URL = "http://localhost:8000"

# Only the first `POST /auth/setup` on a stack can succeed, and the Playwright
# suite bootstraps the very same stack. `e2e/helpers/api.ts` mirrors these
# values verbatim. Change one and you must change the other.
BOOTSTRAP_USER = {
    "username": "testadmin",
    "email": "test-admin@example.com",
    "password": "integration-test-password",
}

# The fixture workflow the git server in `compose/compose.test.yaml` publishes,
# addressed by its compose service name so the API and snakedispatch containers
# can both clone it.
FIXTURE_WORKFLOW_URL = "http://gitserver/workflow.git"

REQUEST_TIMEOUT = 30.0
POLL_INTERVAL = 2.0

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

    Registration lands the account PENDING (`AUTH_REGISTRATION_APPROVAL`
    defaults true), so the admin-authenticated `api` client approves it before
    it can log in. There is no membership-management endpoint yet (phase 2),
    so this is the only way the suite gets a second identity at all: good for
    exercising `instance_visible`/personal-project access from a non-member,
    not for joining a project the `api` admin owns.

    Left behind on the stack afterwards, like every other throwaway account
    this suite creates (see test_auth.py) -- deleting it would also delete its
    personal project, which is more state to juggle for no benefit.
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


def ensure_workspace(api: httpx.Client, project: dict[str, Any]) -> None:
    """Create the project's workspace and poll until it is ready.

    A project needs a materialized workspace before its first run. The fixture
    repo is served locally by the gitserver container, so the clone is fast
    even though the endpoint queues it as a background flow.
    """
    response = api.post(
        f"/api/v1/projects/{project['id']}/workspace",
        json={"workflow": FIXTURE_WORKFLOW_URL},
    )
    assert response.status_code == 202, response.text

    deadline = time.monotonic() + 60.0
    status = "<never fetched>"
    while time.monotonic() < deadline:
        response = api.get(f"/api/v1/projects/{project['id']}/workspace")
        if response.status_code != 200:
            pytest.fail(
                f"GET /api/v1/projects/{project['id']}/workspace answered "
                f"{response.status_code}: {response.text[:500]}"
            )
        status = response.json()["status"]
        if status == "ready":
            return
        time.sleep(POLL_INTERVAL)
    pytest.fail(f"project {project['id']} workspace was still {status!r} after 60s")


def poll_run(api: httpx.Client, run_id: str, until: set[str], timeout: float) -> str:
    """Poll a run until its status lands in `until`, then return that status."""
    deadline = time.monotonic() + timeout
    status = "<never fetched>"
    while time.monotonic() < deadline:
        response = api.get(f"/api/v1/runs/{run_id}")
        if response.status_code != 200:
            pytest.fail(
                f"GET /api/v1/runs/{run_id} answered {response.status_code}: "
                f"{response.text[:500]}"
            )
        status = response.json()["status"]
        if status in until:
            return status
        time.sleep(POLL_INTERVAL)
    pytest.fail(
        f"run {run_id} was still {status} after {timeout}s, "
        f"waiting for one of {sorted(until)}"
    )


# `tests/conftest.py` runs autouse fixtures around every test under `tests/`:
# `fresh_engine` clears the engine caches, `_prefect_harness` boots a throwaway
# Prefect server for the session, and `_eager_flow_runs` monkeypatches the flow
# submission seam. All exist to isolate in-process tests from each other. This
# suite is black-box HTTP against the stack — no app imports, no in-process
# state — so they are overridden away rather than left to run for no reason.
@pytest.fixture(autouse=True)
def fresh_engine() -> None:
    """No in-process engine to rebuild: the database lives in the stack."""


@pytest.fixture(scope="session", autouse=True)
def _prefect_harness() -> None:
    """No in-process Prefect: flows run in the stack's worker."""


@pytest.fixture(autouse=True)
def _eager_flow_runs() -> None:
    """No in-process flow submission to reroute: HTTP is the only surface."""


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
