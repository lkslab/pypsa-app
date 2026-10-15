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

import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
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
# addressed by its compose service name so the api and prefect-worker containers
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


def ensure_workflow(api: httpx.Client, project: dict[str, Any]) -> None:
    """Clone the project's workflow and poll until it is ready.

    A project needs a workflow checkout before its first run. The fixture
    repo is served locally by the gitserver container, so the clone is fast
    even though the endpoint queues it as a background flow.
    """
    response = api.post(
        f"/api/v1/projects/{project['id']}/workflow",
        json={"workflow": FIXTURE_WORKFLOW_URL},
    )
    assert response.status_code == 202, response.text

    deadline = time.monotonic() + 60.0
    status = "<never fetched>"
    while time.monotonic() < deadline:
        response = api.get(f"/api/v1/projects/{project['id']}/workflow")
        if response.status_code != 200:
            pytest.fail(
                f"GET /api/v1/projects/{project['id']}/workflow answered "
                f"{response.status_code}: {response.text[:500]}"
            )
        body = response.json()
        status = body["status"]
        if status == "ready":
            return
        if status == "failed":
            pytest.fail(
                f"project {project['id']} workflow clone failed: {body.get('error')}"
            )
        time.sleep(POLL_INTERVAL)
    pytest.fail(f"project {project['id']} workflow was still {status!r} after 60s")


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


# Mirrors `TERMINAL_STATUSES` in the backend. Spelled out rather than imported,
# because the suite is black-box and only knows the public status strings.
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "CRASHED"}

# The fixture workflow does ship a pixi.lock, but the first run on a cold stack
# still pays for downloading pixi and installing that env from scratch before
# snakemake even starts.
# That is minutes, not seconds. The workflow itself finishes instantly afterwards.
RUN_TIMEOUT = 600.0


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

    A no-op skip when the stack under test was booted without `SLURM_STACK=1`
    (a plain `make test-stack-up`), unless `PYPSA_APP_TEST_REQUIRE_SLURM=1` says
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
    """The id of the `slurm` compute backend, present only behind `SLURM_STACK=1`."""
    return _slurm_backend_id(api, "slurm")


@pytest.fixture(scope="session")
def slurm_noprofile_backend_id(api: httpx.Client) -> str:
    """The id of `slurm-noprofile`, the slurm backend naming a missing profile."""
    return _slurm_backend_id(api, "slurm-noprofile")


def submit_run(
    api: httpx.Client,
    project: dict[str, Any],
    backend_id: str,
    configfile: str,
) -> dict[str, Any]:
    """Submit a run of the fixture workflow and return the created run.

    No `workflow` here, the project's checkout already carries it, so
    `ensure_workflow` must have run first.
    """
    response = api.post(
        "/api/v1/runs/",
        json={
            "project_id": project["id"],
            "configfile": configfile,
            "backend_id": backend_id,
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


# How long a single `run_shell`/`run_python` tool call may take to finish a turn.
TOOL_TIMEOUT = 120.0

# `!dryrun` routes through the same `snakemake` tool a real run uses, which
# needs the project's pixi env installed before it can do anything. The
# dry-run test warms that env with a preceding real run first (its own
# install pays the cold-cache pixi solve `RUN_TIMEOUT` above budgets for), so
# by the time this turn runs the env is already warm and the dry run itself
# is fast. This stays generous only as a ceiling for the turn's own
# machinery, not a second pixi solve.
DRYRUN_TIMEOUT = 600.0


def stack_health(client: httpx.Client) -> dict[str, Any]:
    """`GET /health`, failing the test loudly on anything but 200.

    Not under `/api/v1`, it is the app's own liveness probe, not a versioned
    API route.
    """
    response = client.get("/health")
    if response.status_code != 200:
        pytest.fail(
            f"GET /health answered {response.status_code}: {response.text[:500]}"
        )
    return dict(response.json())


def is_sandboxed(health: dict[str, Any]) -> bool:
    """Whether the agent and the worker's run runtime both run under microvm.

    Mirrors the detail strings `observability/health.py` builds. The agent
    check's detail is `f"microvm {image_digest}"` under the microvm runtime,
    and the `runs` check's detail is the resolved run runtime verbatim,
    config rather than a live report from any backend.
    """
    checks = health["checks"]
    agent_detail = checks["agent"]["detail"]
    return agent_detail.startswith("microvm ") and checks["runs"]["detail"] == "microvm"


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


def create_session(api: httpx.Client, project_id: str) -> dict[str, Any]:
    """Create a throwaway assistant session in `project_id`, uniquely named."""
    response = api.post(
        "/api/v1/agent/sessions/",
        json={"name": f"it-session-{uuid4().hex[:8]}", "project_id": project_id},
    )
    if response.status_code != 201:
        pytest.fail(
            f"POST /api/v1/agent/sessions/ answered {response.status_code}: "
            f"{response.text[:500]}"
        )
    return dict(response.json())


@dataclass(frozen=True)
class Turn:
    """One finished assistant turn, flattened for black-box assertions."""

    status: str
    text: str
    tool_calls: list[dict[str, Any]]


def run_turn(
    api: httpx.Client,
    session_id: str,
    content: str,
    *,
    timeout: float,
    skill: str | None = None,
) -> Turn:
    """Post one user message, invoking `skill` if given, and poll for the reply."""
    body = (
        {"content": content} if skill is None else {"content": content, "skill": skill}
    )
    posted = api.post(f"/api/v1/agent/sessions/{session_id}/messages", json=body)
    if posted.status_code != 200:
        pytest.fail(
            f"POST /api/v1/agent/sessions/{session_id}/messages answered "
            f"{posted.status_code}: {posted.text[:500]}"
        )
    message_id = posted.json()["message_id"]

    deadline = time.monotonic() + timeout
    message: dict[str, Any] | None = None
    last_status = "<never fetched>"
    while time.monotonic() < deadline:
        listed = api.get(f"/api/v1/agent/sessions/{session_id}/messages")
        if listed.status_code != 200:
            pytest.fail(
                f"GET /api/v1/agent/sessions/{session_id}/messages answered "
                f"{listed.status_code}: {listed.text[:500]}"
            )
        found = next((m for m in listed.json() if m["id"] == message_id), None)
        if found is not None:
            last_status = found["status"]
            if last_status != "streaming":
                message = found
                break
        time.sleep(POLL_INTERVAL)
    if message is None:
        pytest.fail(
            f"assistant message {message_id} in session {session_id} was still "
            f"{last_status!r} after {timeout}s"
        )

    parts = message["parts"]["parts"]
    text = "".join(part["text"] for part in parts if part["type"] == "text")
    tool_calls = [part for part in parts if part["type"] == "tool-call"]
    return Turn(status=message["status"], text=text, tool_calls=tool_calls)


def tool_result(turn: Turn) -> dict[str, Any]:
    """Decode the tool result dict the fake model echoed as the turn's text."""
    return dict(json.loads(turn.text))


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
            if _drives_a_direct_exec_tool(item):
                item.add_marker(pytest.mark.skip(reason=NO_DIRECT_EXEC_TOOLS))


# The assistant on dev exposes no `run_shell`, `run_python`, `snakemake` or
# `run_config` to its top-level agent: only its nested agents run commands, and a
# run starts from `submit_bundle`. The scripted fake model cannot reach those
# through a single directive, so main's tests that drive them are skipped here.
NO_DIRECT_EXEC_TOOLS = (
    "dev's assistant has no direct exec or run tool for the fake model to call"
)
_DIRECT_EXEC_TESTS = {"test_a_chat_dispatched_run_naming_slurm_completes_on_it"}


def _drives_a_direct_exec_tool(item: pytest.Item) -> bool:
    return (
        Path(item.path).name == "test_agent_tools.py" or item.name in _DIRECT_EXEC_TESTS
    )
