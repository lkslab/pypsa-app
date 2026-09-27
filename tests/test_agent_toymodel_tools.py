"""The playground's toy model tools over the fixture toy tree.

What is worth pinning: the index rows the model sees, the card in reading
order with its solved values merged in, the code served verbatim, the
committed chart posted byte for byte as a scriptless bundle, the notes
posted verbatim to the reports back channel, the traversal guard, and the
prepare gates (reading needs a knowledge root, showing a chart a project,
a rerun the exec config).
"""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry

from agent import toymodel_tools
from agent.deps import TurnDeps
from agent.playground import playground_agent
from agent.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo
from tests.helpers.agent import tool_names

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
FIGURE = (
    FIXTURE_ROOT
    / "toymodels"
    / "merit-order-dispatch"
    / "figures"
    / "price_series.json"
)
PROJECT_FIGURES = "http://app:8000/api/v1/agent/project-figures"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
            active_skill="playground",
        )


def _project(tmp_path: Path) -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id="p1",
        workflow_url=None,
        workdir=str(tmp_path),
        workflow_status="ready",
        workflow_error=None,
        stage="scoping",
        networks=[],
        specs=None,
    )


def test_the_index_text_names_the_directory_and_every_model(deps: TurnDeps) -> None:
    text = toymodel_tools.toy_index_text(deps)

    assert text.startswith("Toy models (toymodels directory: ")
    assert str(FIXTURE_ROOT / "toymodels") in text
    assert (
        "- merit-order-dispatch: Merit order and marginal pricing "
        "[dispatch, merit-order, marginal-price]"
    ) in text
    assert "- storage-arbitrage:" in text


def test_the_index_text_is_empty_without_the_shelf(tmp_path: Path) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=httpx.AsyncClient(),
        knowledge=KnowledgeConfig(root=str(tmp_path)),
    )
    assert toymodel_tools.toy_index_text(deps) == ""


async def test_list_toy_models_returns_the_rows_and_filters_by_concept(
    deps: TurnDeps,
) -> None:
    rows = await toymodel_tools.list_toy_models_impl(deps)
    assert [row["id"] for row in rows] == ["merit-order-dispatch", "storage-arbitrage"]
    assert rows[0]["figures"] == [
        {"id": "price_series", "shows": "the bus marginal price over the day"}
    ]
    assert rows[1]["builds_on"] == ["merit-order-dispatch"]
    assert rows[0]["pypsa_example"] == "storage-arbitrage"
    assert "pypsa_example" not in rows[1]

    rows = await toymodel_tools.list_toy_models_impl(deps, "Storage")
    assert [row["id"] for row in rows] == ["storage-arbitrage"]

    with pytest.raises(ModelRetry, match="tagged 'nope'"):
        await toymodel_tools.list_toy_models_impl(deps, "nope")


async def test_open_toy_model_reads_in_order_with_the_solved_values(
    deps: TurnDeps,
) -> None:
    card = await toymodel_tools.open_toy_model_impl(deps, "merit-order-dispatch")

    keys = list(card)
    assert keys[:5] == ["id", "title", "summary", "teach", "concepts"]
    assert keys.index("pypsa_example") == keys.index("figures") + 1
    assert card["teach"][0]["figure"] == "price_series"
    assert card["pypsa_example"]["model"] == "storage-arbitrage"
    assert card["numbers"][0]["value"] == 63.75
    assert card["numbers"][0]["unit"] == "EUR/MWh"
    assert card["run"] == {"pypsa": "1.3.0", "solver": "highs", "runtime_s": 0.5}


async def test_open_toy_model_without_results_has_no_run_block(deps: TurnDeps) -> None:
    card = await toymodel_tools.open_toy_model_impl(deps, "storage-arbitrage")

    assert card["id"] == "storage-arbitrage"
    assert "run" not in card


async def test_open_unknown_or_escaping_slug_is_a_retry(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="list_toy_models"):
        await toymodel_tools.open_toy_model_impl(deps, "nope")
    with pytest.raises(ModelRetry, match="list_toy_models"):
        await toymodel_tools.open_toy_model_impl(deps, "../topics/alpha")


async def test_read_toy_code_serves_the_file_verbatim(deps: TurnDeps) -> None:
    code = await toymodel_tools.read_toy_code_impl(deps, "merit-order-dispatch")

    assert code.startswith('"""merit-order-dispatch fixture')
    assert "def build(*, base_mw" in code
    with pytest.raises(ModelRetry):
        await toymodel_tools.read_toy_code_impl(deps, "storage-arbitrage")


@respx.mock
async def test_show_toy_figure_posts_the_committed_bytes_as_a_scriptless_bundle(
    deps: TurnDeps,
) -> None:
    route = respx.post(PROJECT_FIGURES).mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": "a" * 32,
                "directive": '::figure{id="' + "a" * 32 + '"}',
            },
        )
    )

    result = await toymodel_tools.show_toy_figure_impl(
        deps, "merit-order-dispatch", "price_series", caption="the price"
    )

    assert result["figure_id"] == "a" * 32
    request = route.calls[0].request
    body = request.content
    assert FIGURE.read_bytes() in body
    assert b'name="script"\r\n\r\n\r\n' in body
    meta_start = body.index(b'name="meta"')
    meta_json = body[meta_start:].split(b"\r\n\r\n", 1)[1].split(b"\r\n", 1)[0]
    meta = json.loads(meta_json)
    assert meta == {
        "title": "Hourly price",
        "subtitle": "Merit order and marginal pricing",
        "caption": "the price",
        "source": "toy model merit-order-dispatch",
        "networks": [],
    }


async def test_show_unknown_figure_is_a_retry_naming_the_card(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="open_toy_model"):
        await toymodel_tools.show_toy_figure_impl(deps, "merit-order-dispatch", "nope")


@respx.mock
async def test_show_toy_figure_relays_the_validators_rejection(deps: TurnDeps) -> None:
    respx.post(PROJECT_FIGURES).mock(
        return_value=httpx.Response(422, json={"detail": "option.title: not allowed"})
    )
    with pytest.raises(ModelRetry, match=r"option\.title"):
        await toymodel_tools.show_toy_figure_impl(
            deps, "merit-order-dispatch", "price_series"
        )


async def test_the_playground_agent_shows_reading_tools_without_a_project(
    deps: TurnDeps,
) -> None:
    names = await tool_names(deps, agent=playground_agent)

    assert {
        "list_toy_models",
        "open_toy_model",
        "read_toy_code",
    } <= names
    assert {"list_networks", "activate_skill"} <= names
    assert "add_finding" not in names
    # A chart needs a project to file the bundle in, a rerun the exec config.
    assert "show_toy_figure" not in names
    assert "run_toy_script" not in names
    assert "create_figure" not in names
    # Nothing of Bob's analysts or the consultant's study tools.
    assert "plot_network" not in names
    assert "scope_question" not in names
    assert "attach_figure" not in names


async def test_the_playground_agent_shows_the_chart_tools_with_a_project(
    deps: TurnDeps, tmp_path: Path
) -> None:
    deps.project = _project(tmp_path)
    names = await tool_names(deps, agent=playground_agent)
    assert "show_toy_figure" in names
    assert "run_toy_script" not in names

    deps.exec_config = ExecConfig(
        python="python",
        timeout=10,
        output_cap=1000,
        default_repo_url="https://example.invalid/repo",
        dryrun_timeout=10,
        report_run_timeout=600,
    )
    names = await tool_names(deps, agent=playground_agent)
    assert {"run_toy_script", "create_figure", "regenerate_figure"} <= names
