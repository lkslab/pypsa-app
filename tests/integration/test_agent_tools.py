"""The assistant's exec tools and dry-run, driven black-box over the fakellm stack.

Each test creates its own uniquely named session and drives it with a
`!shell`/`!python`/`!dryrun` directive; `tests/helpers/fakellm.py` (Task 1)
turns that into the matching `run_shell`/`run_python`/`snakemake` tool call and
echoes the executed tool's result dict back as the turn's text, so
`tool_result` can assert on it directly. Two tests need no sandbox and pass on
both CI shapes; three assert on sandbox isolation and skip under
`unsafe-process`.

`submit_run`/`local_backend_id`/`TERMINAL`/`RUN_TIMEOUT` still live in
`test_runs.py` as of this module (Task 3 moves them into `conftest.py`); this
module imports them from there in the meantime rather than redefining them, so
once that move lands this file only needs its import line updated.
"""

import re
from typing import Any
from uuid import uuid4

import httpx

from tests.integration.conftest import (
    DRYRUN_TIMEOUT,
    TOOL_TIMEOUT,
    create_session,
    ensure_workspace,
    poll_run,
    run_turn,
    tool_result,
)
from tests.integration.test_runs import (
    RUN_TIMEOUT,
    TERMINAL,
    local_backend_id,  # noqa: F401  (a fixture, looked up by this name in test signatures)
    submit_run,
)


def _assert_data_paths_confined(text: str, prefix: str) -> None:
    """Every `/data/` substring in `text` must start a path under `prefix`."""
    for match in re.finditer(r"/data/", text):
        tail = text[match.start() : match.start() + len(prefix)]
        assert tail == prefix, text[match.start() : match.start() + 200]


def test_shell_tool_writes_and_reads_back_through_the_workdir(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """`!shell` drives `run_shell`, and its output lands in the real workdir."""
    ensure_workspace(api, project)
    session = create_session(api, project["id"])
    marker = f"probe-{uuid4().hex[:8]}"

    turn = run_turn(
        api,
        session["id"],
        f"!shell mkdir -p results && echo {marker} > results/probe.txt "
        "&& cat results/probe.txt",
        timeout=TOOL_TIMEOUT,
    )
    assert turn.status == "complete", turn
    assert len(turn.tool_calls) == 1, turn.tool_calls
    assert turn.tool_calls[0]["name"] == "run_shell", turn.tool_calls

    result = tool_result(turn)
    assert result["exit_code"] == 0, result

    content = api.get(
        f"/api/v1/projects/{project['id']}/workdir/results/probe.txt",
        params={"format": "text"},
    )
    assert content.status_code == 200, content.text
    assert marker in content.text, content.text


def test_dry_run_reports_the_workflow_dag_confined_to_the_workdir(
    api: httpx.Client,
    project: dict[str, Any],
    local_backend_id: str,  # noqa: F811  (the fixture imported above, by name)
) -> None:
    """`!dryrun` drives `snakemake(execute=False)` once the pixi env is warm.

    The preceding real run (`submit_run` + `poll_run` to `COMPLETED`, bounded
    by `RUN_TIMEOUT`) is what installs the project's pixi env from a cold
    cache -- the slow part. By the time this turn starts, that env is already
    warm, so the dry run itself only invokes `snakemake --dry-run` against it
    and finishes quickly; `DRYRUN_TIMEOUT` is just a generous ceiling for the
    turn's own machinery, not a second pixi solve.
    """
    ensure_workspace(api, project)
    run = submit_run(api, project, local_backend_id, "config/config.yaml")
    run_status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert run_status == "COMPLETED", run_status

    session = create_session(api, project["id"])
    turn = run_turn(
        api,
        session["id"],
        "!dryrun config/config.yaml --forceall",
        timeout=DRYRUN_TIMEOUT,
    )
    assert turn.status == "complete", turn
    assert len(turn.tool_calls) == 1, turn.tool_calls
    assert turn.tool_calls[0]["name"] == "snakemake", turn.tool_calls

    result = tool_result(turn)
    assert result["exit_code"] == 0, result

    stdout = result["stdout"]
    for rule in ("write_output", "per_sample", "build_shared"):
        assert rule in stdout, stdout

    workdir_prefix = f"/data/projects/{project['id']}"
    _assert_data_paths_confined(stdout, workdir_prefix)
    _assert_data_paths_confined(result["stderr"], workdir_prefix)


def test_sandbox_hides_app_state_and_sibling_projects(
    api: httpx.Client, project: dict[str, Any], sandboxed_stack: None
) -> None:
    """A tool-call sandbox sees its own workdir, not `.pypsa-app/` or other projects."""
    ensure_workspace(api, project)

    created = api.post("/api/v1/projects/", json={"name": f"it-{uuid4().hex[:8]}"})
    assert created.status_code == 201, created.text
    other_project = created.json()
    try:
        session = create_session(api, project["id"])
        turn = run_turn(
            api,
            session["id"],
            "!shell ls -A .pypsa-app; echo ---; ls /data/projects",
            timeout=TOOL_TIMEOUT,
        )
        assert turn.status == "complete", turn
        result = tool_result(turn)

        before, separator, after = result["stdout"].partition("---")
        assert separator == "---", result["stdout"]
        assert before.strip() == "", result["stdout"]
        assert other_project["id"] not in after, result["stdout"]
    finally:
        try:
            api.delete(f"/api/v1/projects/{other_project['id']}")
        except httpx.HTTPError:
            pass


def test_sandbox_env_and_network_are_isolated(
    api: httpx.Client, project: dict[str, Any], sandboxed_stack: None
) -> None:
    """No app secrets in the guest env, and no route to the public internet."""
    ensure_workspace(api, project)
    session = create_session(api, project["id"])

    turn = run_turn(
        api,
        session["id"],
        "!shell env | grep -c -E '^(AGENT_|DATABASE_URL|REDIS_URL|OIDC_|PREFECT_)' ; "
        "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), 3)\"",
        timeout=TOOL_TIMEOUT,
    )
    assert turn.status == "complete", turn

    result = tool_result(turn)
    first_line = result["stdout"].splitlines()[0] if result["stdout"] else ""
    assert first_line == "0", result["stdout"]
    assert result["exit_code"] != 0, result


def test_python_tool_writes_land_on_host_with_default_mode(
    api: httpx.Client, project: dict[str, Any], sandboxed_stack: None
) -> None:
    """A `!python` write reaches the host workdir with the default file mode."""
    ensure_workspace(api, project)
    session = create_session(api, project["id"])
    marker = f"from-python-{uuid4().hex[:8]}"
    script = (
        "from pathlib import Path\n"
        'Path("results").mkdir(parents=True, exist_ok=True)\n'
        f'Path("results/from-python.txt").write_text("{marker}\\n")\n'
    )

    write_turn = run_turn(
        api, session["id"], f"!python\n{script}", timeout=TOOL_TIMEOUT
    )
    assert write_turn.status == "complete", write_turn
    assert len(write_turn.tool_calls) == 1, write_turn.tool_calls
    assert write_turn.tool_calls[0]["name"] == "run_python", write_turn.tool_calls
    write_result = tool_result(write_turn)
    assert write_result["exit_code"] == 0, write_result

    content = api.get(
        f"/api/v1/projects/{project['id']}/workdir/results/from-python.txt",
        params={"format": "text"},
    )
    assert content.status_code == 200, content.text
    assert marker in content.text, content.text

    mode_turn = run_turn(
        api,
        session["id"],
        "!shell stat -c %a results/from-python.txt",
        timeout=TOOL_TIMEOUT,
    )
    assert mode_turn.status == "complete", mode_turn
    mode_result = tool_result(mode_turn)
    assert mode_result["stdout"].strip() == "644", mode_result
