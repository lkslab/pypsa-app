"""Plain helpers for the black-box integration suite: constants and HTTP calls.

Imports stdlib, `httpx` and `pytest` only, so the suite stays black-box.
"""

import json
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.support.waiting import wait_for

# Only the first `POST /auth/setup` succeeds, so Playwright reads this same file.
BOOTSTRAP_USER = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "stack_user.json").read_text()
)

# Addressed by compose service name so the api and worker containers can both clone it.
FIXTURE_WORKFLOW_URL = "http://gitserver/workflow.git"

REQUEST_TIMEOUT = 30.0
POLL_INTERVAL = 2.0

# Assistant message statuses that have not settled yet.
OPEN_MESSAGE_STATUSES = frozenset({"queued", "streaming"})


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

    last = ["<never fetched>"]

    def ready() -> bool | None:
        response = api.get(f"/api/v1/projects/{project['id']}/workflow")
        if response.status_code != 200:
            pytest.fail(
                f"GET /api/v1/projects/{project['id']}/workflow answered "
                f"{response.status_code}: {response.text[:500]}"
            )
        body = response.json()
        if body["status"] == "failed":
            pytest.fail(
                f"project {project['id']} workflow clone failed: {body.get('error')}"
            )
        last[0] = body["status"]
        return True if body["status"] == "ready" else None

    wait_for(
        ready,
        timeout=60.0,
        interval=POLL_INTERVAL,
        message=lambda: (
            f"project {project['id']} workflow was not ready after 60s, "
            f"was still {last[0]!r}"
        ),
    )


def poll_run(api: httpx.Client, run_id: str, until: set[str], timeout: float) -> str:
    """Poll a run until its status lands in `until`, then return that status."""

    last = ["<never fetched>"]

    def landed() -> str | None:
        response = api.get(f"/api/v1/runs/{run_id}")
        if response.status_code != 200:
            pytest.fail(
                f"GET /api/v1/runs/{run_id} answered {response.status_code}: "
                f"{response.text[:500]}"
            )
        status = response.json()["status"]
        last[0] = status
        return status if status in until else None

    return wait_for(
        landed,
        timeout=timeout,
        interval=POLL_INTERVAL,
        message=lambda: (
            f"run {run_id} did not reach one of {sorted(until)} in {timeout}s, "
            f"was still {last[0]!r}"
        ),
    )


# Mirrors the backend `TERMINAL_STATUSES`, not imported as the suite is black-box.
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "CRASHED"}

# A cold stack's first run downloads pixi and installs the env, which takes minutes.
RUN_TIMEOUT = 600.0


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


PUBLISH_TIMEOUT = 300.0


def get_run(api: httpx.Client, run_id: str) -> dict[str, Any]:
    """`GET` one run, failing on anything but 200."""
    response = api.get(f"/api/v1/runs/{run_id}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def wait_published(api: httpx.Client, run_id: str) -> dict[str, Any]:
    """Wait until the run is published, a new run in its project needs that."""

    def published() -> dict[str, Any] | None:
        run = get_run(api, run_id)
        return run if run["published"] is True else None

    return wait_for(
        published,
        timeout=PUBLISH_TIMEOUT,
        interval=2.0,
        message=lambda: f"run {run_id} never became published",
    )


def submit_run_once_published(
    api: httpx.Client, project: dict[str, Any], backend_id: str, configfile: str
) -> dict[str, Any]:
    """`submit_run`, retried while an earlier run's publish is pending (409)."""
    body = {
        "project_id": project["id"],
        "configfile": configfile,
        "backend_id": backend_id,
    }

    def accepted() -> dict[str, Any] | None:
        response = api.post("/api/v1/runs/", json=body)
        if (
            response.status_code == 409
            and response.json().get("code") == "publish_pending"
        ):
            return None
        assert response.status_code == 201, response.text
        return dict(response.json())

    return wait_for(
        accepted,
        timeout=PUBLISH_TIMEOUT,
        interval=2.0,
        message=lambda: f"project {project['id']} kept refusing runs as unpublished",
    )


def run_jobs(api: httpx.Client, run_id: str) -> dict[str, Any]:
    """The run's jobs body, `GET /api/v1/runs/{run_id}/jobs`."""
    response = api.get(f"/api/v1/runs/{run_id}/jobs")
    assert response.status_code == 200, response.text
    return dict(response.json())


def cache_outcome(jobs_body: dict[str, Any], rule: str) -> str | None:
    """The one `cache` outcome every job of `rule` in a run's jobs body shares."""
    matching = [j for j in jobs_body["jobs"] if j["rule"] == rule]
    assert matching, jobs_body
    outcomes: set[str | None] = {job["cache"] for job in matching}
    assert len(outcomes) == 1, jobs_body
    return next(iter(outcomes))


def rule_cached_count(jobs_body: dict[str, Any], rule: str) -> int:
    """The `cached` count of `rule`'s row in a run's jobs body."""
    matching = [r for r in jobs_body["rules"] if r["rule"] == rule]
    assert matching, jobs_body
    return int(matching[0]["cached"])


# compose/compose.yaml's `name:` unless the environment overrides it, as compose does.
COMPOSE_PROJECT = os.environ.get("COMPOSE_PROJECT_NAME") or "pypsa-app"

# Fails naming the first output that is not a link to a blob of the tier at
# $1 with a pointer naming it, or the old output-cache path ($2...) that exists.
# A microvm guest's symlink lands on the host as a file holding its target, marked by
# the `user.msb.override_stat` xattr whose mode field says symlink.
_PSEUDO_LINK = (
    "import os, stat, struct, sys; "
    "raw = os.getxattr(sys.argv[1], 'user.msb.override_stat'); "
    "sys.exit(not stat.S_ISLNK(struct.unpack('<5I', raw)[3]))"
)

_TIER_CHECK = r"""
root=$1; shift
for old in "$@"; do
    [ -e "$old" ] && { echo "old output cache written: $old"; exit 1; }
done
while read -r path; do
    if [ -L "$path" ]; then
        target=$(readlink "$path")
    elif python3 -c "$_PSEUDO_LINK" "$path"; then
        target=$(cat "$path")
    else
        echo "not a link: $path"; exit 1
    fi
    case "$target" in
        "$root"/objects/??/*) ;;
        *) echo "link outside $root/objects: $path -> $target"; exit 1 ;;
    esac
    hash=${target##*/}
    grep -rqs "^$hash " "$root/index" || { echo "no pointer names $hash"; exit 1; }
done
"""


def service_shell(service: str, script: str, *args: str, stdin: str = "") -> str:
    """Run `script` under `sh` in the stack's `service` container, return stdout.

    The only way the suite sees inside the stack: the API lists workdirs but
    not where their symlinks point.
    """
    containers = subprocess.run(
        [
            "docker", "ps", "-q",
            "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}",
            "--filter", f"label=com.docker.compose.service={service}",
        ],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert len(containers) == 1, f"{service}: {containers}"
    done = subprocess.run(
        ["docker", "exec", "-i", containers[0], "sh", "-c", script, "sh", *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, (
        f"{service} sh -c {shlex.quote(script)}: {done.stdout}{done.stderr}"
    )
    return done.stdout


def _compose_service(verb: str, service: str) -> None:
    """`docker compose <verb> <service>` against the running stack's project."""
    containers = subprocess.run(
        [
            "docker", "ps", "-aq",
            "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}",
            "--filter", f"label=com.docker.compose.service={service}",
        ],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert len(containers) == 1, f"{service}: {containers}"
    subprocess.run(["docker", verb, containers[0]], capture_output=True, check=True)


def compose_stop(service: str) -> None:
    """Stop the stack's `service` container, leaving it defined."""
    _compose_service("stop", service)


def compose_start(service: str) -> None:
    """Start the stack's stopped `service` container again."""
    _compose_service("start", service)


def assert_stored_in_tier(
    service: str, root: str, outputs: list[str], old_caches: list[str]
) -> None:
    """Each output is a link, real or a microvm pseudo-symlink, to a blob under
    `root/objects` with a pointer in `root/index`, and no old output-cache exists."""
    service_shell(
        service,
        f"_PSEUDO_LINK={shlex.quote(_PSEUDO_LINK)}\n{_TIER_CHECK}",
        root,
        *old_caches,
        stdin="\n".join(outputs) + "\n",
    )


# How long a single `run_shell`/`run_python` tool call may take to finish a turn.
TOOL_TIMEOUT = 120.0

# The dry-run test warms the pixi env first, so this only bounds the turn.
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
    """Whether the exec host runs under microvm."""
    return bool(health["checks"]["exec_host"]["detail"].startswith("microvm "))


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


def session_messages(api: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    """The session view's messages, oldest first."""
    viewed = api.get(f"/api/v1/agent/sessions/{session_id}")
    if viewed.status_code != 200:
        pytest.fail(
            f"GET /api/v1/agent/sessions/{session_id} answered "
            f"{viewed.status_code}: {viewed.text[:500]}"
        )
    return list(viewed.json()["messages"])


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
) -> Turn:
    """Post one user message and poll for the reply."""
    posted = api.post(
        f"/api/v1/agent/sessions/{session_id}/messages", json={"content": content}
    )
    if posted.status_code != 200:
        pytest.fail(
            f"POST /api/v1/agent/sessions/{session_id}/messages answered "
            f"{posted.status_code}: {posted.text[:500]}"
        )
    message_id = posted.json()["message_id"]

    last = ["<never fetched>"]

    def settled() -> dict[str, Any] | None:
        messages = session_messages(api, session_id)
        found = next((m for m in messages if m["id"] == message_id), None)
        if found is not None:
            last[0] = found["status"]
        if found is not None and found["status"] not in OPEN_MESSAGE_STATUSES:
            return found
        return None

    message = wait_for(
        settled,
        timeout=timeout,
        interval=POLL_INTERVAL,
        message=lambda: (
            f"assistant message {message_id} in session {session_id} "
            f"did not settle in {timeout}s, was still {last[0]!r}"
        ),
    )

    parts = message["parts"]["parts"]
    text = "".join(part["text"] for part in parts if part["type"] == "text")
    tool_calls = [part for part in parts if part["type"] == "tool-call"]
    return Turn(status=message["status"], text=text, tool_calls=tool_calls)


def tool_result(turn: Turn) -> dict[str, Any]:
    """Decode the tool result dict the fake model echoed as the turn's text."""
    return dict(json.loads(turn.text))
