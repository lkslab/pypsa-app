"""Figure tools: attach_figure (plain static image), create_figure and
regenerate_figure (a model-authored script run through the VM and
handed to the project-figures back channel)."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry

from agent import tools
from agent.context import TREE
from agent.figure_tools import (
    attach_figure_impl,
    create_figure_impl,
    regenerate_figure_impl,
)
from agent.tools import TurnDeps
from agent_contract.schemas import ProjectDirInfo
from runner.percall.executor import ExecutorError, LocalExecutor
from runner.percall.models import ExecConfig
from tests.helpers.agent import run_context, tool_names
from tests.helpers.back_channel import refusal

FIGURES_BACKCHANNEL = "http://app:8000/api/v1/agent/figures"
PROJECT_FIGURES_BACKCHANNEL = "http://app:8000/api/v1/agent/project-figures"
LIVE_RUN_BACKCHANNEL = "http://app:8000/api/v1/agent/workdir/live-run"
IDLE = {"run_id": None, "status": None, "name": None, "cancellable": False}


def _mock_idle() -> None:
    respx.get(LIVE_RUN_BACKCHANNEL).mock(return_value=httpx.Response(200, json=IDLE))


PROJECT_ID = "11111111-1111-1111-1111-111111111111"

_WRITE_SPEC_SCRIPT = (
    "import json, sys\n"
    "json.dump({'version': 1, 'option': {}}, open(sys.argv[1], 'w'))\n"
)

FIGURE_GUIDE = TREE.render("figure-guide")


@pytest.fixture
def exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )


@pytest.fixture
def project(tmp_path: Path) -> ProjectDirInfo:
    workdir = tmp_path / "projects" / PROJECT_ID
    workdir.mkdir(parents=True)
    return ProjectDirInfo(
        project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(workdir)
    )


@pytest.fixture
async def deps(exec_config: ExecConfig, project: ProjectDirInfo):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            exec_config=exec_config,
            project=project,
            executor=LocalExecutor(),
        )


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


# --- attach_figure -------------------------------------------------------------


@respx.mock
async def test_attach_figure_posts_multipart_and_returns_reference(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "chart.png").write_bytes(b"\x89PNGdata")
    route = respx.post(FIGURES_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": "abc123.png",
                "name": "Chart",
                "caption": "a caption",
                "media_type": "image/png",
            },
        )
    )

    result = await attach_figure_impl(deps, "chart.png", "Chart", "a caption")

    assert route.called
    body = route.calls[0].request.read()
    assert b'name="figure_id"' not in body
    assert b"chart.png" in body
    assert b"\x89PNGdata" in body
    assert b'name="name"' in body
    assert b"Chart" in body
    assert b'name="caption"' in body
    assert b"a caption" in body
    assert result == {
        "figure_id": "abc123.png",
        "name": "Chart",
        "caption": "a caption",
        "media_type": "image/png",
    }


async def test_attach_figure_missing_file_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry):
        await attach_figure_impl(deps, "missing.png", "Chart")


@pytest.mark.parametrize("bad_path", ["../escape.png", "/etc/passwd"])
async def test_attach_figure_rejects_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await attach_figure_impl(deps, bad_path, "Chart")


async def test_attach_figure_refuses_a_symlink_outside_the_project(
    deps: TurnDeps, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    (_project_path(deps) / "chart.png").symlink_to(outside)

    with pytest.raises(ModelRetry):
        await attach_figure_impl(deps, "chart.png", "Chart")


async def test_attach_figure_refuses_a_symlink_planted_at_the_resolved_path(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink swapped in after the path check must be refused by the
    open itself, not read through."""
    import agent.figure_tools as figure_tools_module

    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    root = _project_path(deps)
    (root / "chart.png").symlink_to(outside)
    monkeypatch.setattr(figure_tools_module, "_safe_path", lambda _root, p: root / p)

    with pytest.raises(ModelRetry, match="Could not read"):
        await attach_figure_impl(deps, "chart.png", "Chart")


@respx.mock
async def test_attach_figure_422_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "chart.txt").write_bytes(b"not an image")
    respx.post(FIGURES_BACKCHANNEL).mock(
        return_value=refusal(422, "unsupported figure type")
    )

    result = await attach_figure_impl(deps, "chart.txt", "Chart")

    assert result == {"error": "unsupported figure type"}


# --- create_figure ---------------------------------------------------------


@respx.mock
async def test_create_figure_runs_script_and_posts_the_bundle(deps: TurnDeps) -> None:
    _mock_idle()
    route = respx.post(PROJECT_FIGURES_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": "deadbeef" * 4,
                "project_id": PROJECT_ID,
                "title": "Capacity mix",
                "directive": '::figure{id="deadbeefdeadbeefdeadbeefdeadbeef"}',
            },
        )
    )

    result = await create_figure_impl(
        deps, _WRITE_SPEC_SCRIPT, "Capacity mix", caption="a caption"
    )

    assert route.called
    request = route.calls[0].request
    body = request.read()
    assert b'name="script"' in body
    assert _WRITE_SPEC_SCRIPT.encode() in body
    assert b'name="meta"' in body
    meta_field = next(
        part
        for part in body.split(b"--")
        if b'name="meta"' in part and b"filename=" not in part
    )
    meta_json = meta_field.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n", 1)[0]
    meta = json.loads(meta_json)
    assert meta == {
        "title": "Capacity mix",
        "subtitle": "",
        "caption": "a caption",
        "source": "",
        "networks": [],
    }
    assert b'filename="figure.json"' in body
    assert b'{"version": 1, "option": {}}' in body
    assert result["figure_id"] == "deadbeef" * 4
    assert result["directive"].startswith("::figure{")


async def test_create_figure_failing_script_is_retryable_and_never_posts(
    deps: TurnDeps,
) -> None:
    script = "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n"

    with respx.mock:
        _mock_idle()
        route = respx.post(PROJECT_FIGURES_BACKCHANNEL)
        with pytest.raises(ModelRetry, match="exited with 3"):
            await create_figure_impl(deps, script, "Broken chart")
        assert not route.called


@respx.mock
async def test_create_figure_422_returns_the_findings_as_an_error(
    deps: TurnDeps,
) -> None:
    _mock_idle()
    findings = "option.series: at least one series is required"
    respx.post(PROJECT_FIGURES_BACKCHANNEL).mock(return_value=refusal(422, findings))

    result = await create_figure_impl(deps, _WRITE_SPEC_SCRIPT, "Bad chart")

    assert result == {"error": findings}


# --- regenerate_figure -------------------------------------------------------


@respx.mock
async def test_regenerate_figure_fetches_reruns_and_puts(deps: TurnDeps) -> None:
    _mock_idle()
    figure_id = "deadbeef" * 4
    get_route = respx.get(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "figure_id": figure_id,
                "script": _WRITE_SPEC_SCRIPT,
                "meta": {
                    "title": "Capacity mix",
                    "subtitle": None,
                    "caption": None,
                    "source": None,
                    "networks": "custom",
                    "session_id": None,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                },
            },
        )
    )
    put_route = respx.put(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "figure_id": figure_id,
                "project_id": PROJECT_ID,
                "title": "Capacity mix",
                "directive": f'::figure{{id="{figure_id}"}}',
            },
        )
    )

    result = await regenerate_figure_impl(deps, figure_id)

    assert get_route.called
    assert put_route.called
    put_body = put_route.calls[0].request.read()
    assert b'{"version": 1, "option": {}}' in put_body
    assert result["figure_id"] == figure_id
    assert result["directive"] == f'::figure{{id="{figure_id}"}}'


@respx.mock
async def test_regenerate_figure_failing_script_is_retryable_and_never_puts(
    deps: TurnDeps,
) -> None:
    _mock_idle()
    figure_id = "deadbeef" * 4
    script = "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n"
    respx.get(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "figure_id": figure_id,
                "script": script,
                "meta": {
                    "title": "Capacity mix",
                    "subtitle": None,
                    "caption": None,
                    "source": None,
                    "networks": "custom",
                    "session_id": None,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                },
            },
        )
    )
    put_route = respx.put(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}")

    with pytest.raises(ModelRetry, match="exited with 3"):
        await regenerate_figure_impl(deps, figure_id)

    assert not put_route.called


@respx.mock
async def test_regenerate_figure_422_returns_the_findings_as_an_error(
    deps: TurnDeps,
) -> None:
    _mock_idle()
    figure_id = "deadbeef" * 4
    findings = "option.series: at least one series is required"
    respx.get(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "figure_id": figure_id,
                "script": _WRITE_SPEC_SCRIPT,
                "meta": {
                    "title": "Capacity mix",
                    "subtitle": None,
                    "caption": None,
                    "source": None,
                    "networks": "custom",
                    "session_id": None,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                },
            },
        )
    )
    respx.put(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}").mock(
        return_value=refusal(422, findings)
    )

    result = await regenerate_figure_impl(deps, figure_id)

    assert result == {"error": findings}


# --- gating and instructions --------------------------------------------------


async def test_figure_tools_exposed_with_exec_config_and_project(
    deps: TurnDeps,
) -> None:
    names = await tool_names(deps)

    assert {"attach_figure", "create_figure", "regenerate_figure"} <= names


async def test_figure_tools_hidden_without_exec_config(deps: TurnDeps) -> None:
    deps.exec_config = None

    names = await tool_names(deps)

    assert names & {"attach_figure", "create_figure", "regenerate_figure"} == set()


async def test_instructions_contain_the_figure_guide(deps: TurnDeps) -> None:
    """The figure guide reaches an exec turn's instructions regardless of
    the study skill, since attach_figure is visible whenever exec is on."""
    instructions = tools.project_instructions(run_context(deps))

    assert FIGURE_GUIDE in instructions


def test_figure_guide_carves_sankey_out_of_the_dataset_recommendation() -> None:
    """Sankey's series reads nodes/links directly, not a dataset. The guide
    must not lump it in with the dataset-plus-encode shapes, and the no-row-
    data rule must be scoped to dataset-driven charts so it doesn't contradict
    the sankey exception."""
    assert "sankey" not in FIGURE_GUIDE.split("Sankey is the one exception")[0]
    assert "nodes and links" in FIGURE_GUIDE
    assert "For a dataset-driven chart, never put row data" in FIGURE_GUIDE


def test_figure_guide_describes_the_script_convention() -> None:
    """The script writes its figure.json to sys.argv[1], reading the
    record's own directory layout, per Task 8."""
    assert "sys.argv[1]" in FIGURE_GUIDE
    assert "manifest.json" in FIGURE_GUIDE
    assert "dims/snapshots.parquet" in FIGURE_GUIDE
    assert "dims/components/<Type>.parquet" in FIGURE_GUIDE
    assert "dims/connections/<Type>.parquet" in FIGURE_GUIDE
    assert "inputs/<attribute>.parquet" in FIGURE_GUIDE
    assert "outputs/<attribute>.parquet" in FIGURE_GUIDE
    for column in (
        "name",
        "bus",
        "snapshot",
        "period",
        "scenario",
        "attribute",
        "breakpoint",
        "value",
    ):
        assert column in FIGURE_GUIDE


def test_figure_guide_prefers_render_plot_over_a_script() -> None:
    assert "render_plot" in FIGURE_GUIDE
    assert "list_plots" in FIGURE_GUIDE
    assert "regenerate_figure" in FIGURE_GUIDE


def test_figure_guide_drops_the_write_file_attach_figure_workflow() -> None:
    """Stale wording (Task 8's known-stale spot): figure.json is no longer
    written with write_file and attached with attach_figure, and there is no
    figure_id re-attach-replaces-in-place claim -- create_figure/
    regenerate_figure own the whole round trip now."""
    assert "attach_figure" not in FIGURE_GUIDE
    assert "write_file" not in FIGURE_GUIDE
    assert "replaces the chart in place" not in FIGURE_GUIDE


async def test_figure_guide_absent_without_exec_config(deps: TurnDeps) -> None:
    deps.exec_config = None

    instructions = tools.project_instructions(run_context(deps))

    assert FIGURE_GUIDE not in instructions


async def test_figure_guide_absent_without_project(deps: TurnDeps) -> None:
    deps.project = None

    instructions = tools.project_instructions(run_context(deps))

    assert FIGURE_GUIDE not in instructions


class _RefusingExecutor(LocalExecutor):
    async def run(self, *args, **kwargs):
        msg = ".pixi in the project is not a plain directory"
        raise ExecutorError(msg)


@respx.mock
async def test_create_figure_executor_error_is_a_tool_error_not_a_crash(
    deps: TurnDeps,
) -> None:
    _mock_idle()
    deps.executor = _RefusingExecutor()
    route = respx.post(PROJECT_FIGURES_BACKCHANNEL)

    result = await create_figure_impl(deps, _WRITE_SPEC_SCRIPT, "Chart")

    assert result == {"error": ".pixi in the project is not a plain directory"}
    assert not route.called


@respx.mock
async def test_regenerate_figure_executor_error_is_a_tool_error_not_a_crash(
    deps: TurnDeps,
) -> None:
    _mock_idle()
    deps.executor = _RefusingExecutor()
    figure_id = "deadbeef" * 4
    respx.get(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}").mock(
        return_value=httpx.Response(200, json={"figure_id": figure_id, "script": "x"})
    )
    put_route = respx.put(f"{PROJECT_FIGURES_BACKCHANNEL}/{figure_id}")

    result = await regenerate_figure_impl(deps, figure_id)

    assert result == {"error": ".pixi in the project is not a plain directory"}
    assert not put_route.called
