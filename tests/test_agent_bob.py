"""Bob's text and landing block: what a turn outside the study is prompted with.

Bob is the context tree's default agent (`agents/bob.md` under the
`SYSTEM.md` root); the landing block is `agent.prompt.landing_text`.
"""

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent import tools
from pypsa_app.backend.agent.artifact_tools import SPECS_HEADING
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.prompt import (
    LEGEND_HEADING,
    PLOTS_HEADING,
    landing_text,
    project_instructions_text,
)
from pypsa_app.backend.referee.specs import specs_scaffold
from pypsa_app.backend.schemas.turn import (
    KnowledgeConfig,
    ProjectDirInfo,
    ProjectNetwork,
)
from runner.percall.models import ExecConfig
from tests.helpers.agent import backticked_tool_mentions, bare_deps, tool_names
from tests.helpers.prompts import (
    BOB_INSTRUCTIONS as INSTRUCTIONS,
)
from tests.helpers.prompts import (
    KNOWLEDGE_RULES,
    LANDING_HEADING,
    STATE_EMPTY,
    STATE_OWN,
    state_study,
)

# Bob's identity opens the root; his body is his method.
BOB = TREE.system.split("\n\n", 1)[0]
BOB_METHOD = TREE.default.body
STUDY_BODY = TREE.skill("study").body

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
SPECS = """\
schema_version: "1"
keys:
  question:
    value: "How much offshore wind does Germany need by 2040?"
    why: "user's words"
"""


def _project(**overrides: object) -> ProjectDirInfo:
    fields: dict[str, object] = {
        "project_id": PROJECT_ID,
        "workflow_url": "http://repo",
        "workdir": f"/nonexistent/projects/{PROJECT_ID}",
        "stage": "scoping",
    }
    fields.update(overrides)
    return ProjectDirInfo.model_validate(fields)


def _network(**overrides: object) -> ProjectNetwork:
    fields: dict[str, object] = {
        "path": "n1",
        "name": "study",
        "solved": True,
        "run_id": None,
        "snapshots": {"count": 8760},
        "bus_carriers": ["AC", "H2"],
        "countries": ["DE"],
    }
    fields.update(overrides)
    return ProjectNetwork.model_validate(fields)


# --- landing_text ---------------------------------------------------------------


def test_landing_text_reads_a_studys_results() -> None:
    project = _project(networks=[_network(run_id="r1")], specs=SPECS)

    text = landing_text(project)

    assert text.startswith(LANDING_HEADING)
    assert "- study (n1): solved; from run r1; 8760 snapshots; carriers: AC, H2" in text
    assert SPECS_HEADING in text
    assert (
        "question: How much offshore wind does Germany need by 2040? (user's words)"
        in text
    )
    assert text.rstrip("\n").endswith(state_study("r1"))


def test_landing_text_reads_the_users_own_network() -> None:
    project = _project(
        networks=[_network(solved=False, name="")], specs=specs_scaffold(None)
    )

    text = landing_text(project)

    assert "- unnamed (n1): not solved; brought in" in text
    assert "no keys settled yet" in text
    assert text.rstrip("\n").endswith(STATE_OWN)


def test_landing_text_marks_a_network_added_since_the_last_reply() -> None:
    project = _project(
        networks=[_network(), _network(path="n2", name="fresh", new_since_reply=True)],
        specs=specs_scaffold(None),
    )

    text = landing_text(project)

    assert "- study (n1): solved; brought in; 8760 snapshots" in text
    assert "- fresh (n2): solved; brought in; new since your last reply; 8760" in text


def test_bob_offers_network_plots_instead_of_drawing_them_unasked() -> None:
    method = " ".join(BOB_METHOD.split())
    assert "right away" not in method
    assert "offering a plot from its line" in method
    assert "runs only when the user asks for a chart or plots" in method
    assert "never charted" in method
    assert "never describe the figure" in method


def test_bob_answers_a_networks_numbers_with_statistics() -> None:
    """Cost, energy by carrier and a sanity check are `statistics` answers;
    a stored network has no objective to hunt for and SQL is the exception."""
    method = " ".join(BOB_METHOD.split())
    assert "`statistics` answers a network's numbers" in method
    assert "the total is capex plus opex" in method
    assert "stored network holds no objective" in method
    assert "`query_network` is for one number no statistic carries" in method
    assert "never a schema search" in method
    system = " ".join(KNOWLEDGE_RULES.split())
    assert "A network in the project is no model question" in system
    assert "never from a card" in system


def test_bob_treats_the_users_networks_as_one_set_to_compare() -> None:
    method = " ".join(BOB_METHOD.split())
    assert "name them and ask which" not in method
    assert "gets the same plot on each of them, the first listed first" in method
    assert "a message naming one gets that one alone" in method


def test_bob_files_the_project_report_only_on_a_yes() -> None:
    method = " ".join(BOB_METHOD.split())
    assert "Findings" not in method
    assert "only on an explicit yes, never unasked" in method
    assert "offer to send it there in one line" in method


def test_landing_text_lists_each_networks_plots_and_the_legend() -> None:
    project = _project(
        networks=[
            _network(
                plots=["02-annual-energy-flows", "06-cost-treemap"],
                board=["02-annual-energy-flows"],
            ),
            _network(
                path="n2", name="raw", solved=False, plots=["01-energy-flow-graph"]
            ),
        ],
        specs=specs_scaffold(None),
    )

    text = landing_text(project)

    assert PLOTS_HEADING in text
    assert "- study (n1): 02 06; on the board: 02" in text
    assert "- raw (n2): 01" in text
    assert LEGEND_HEADING in text
    assert "02 02-annual-energy-flows: How much energy each carrier" in text
    assert text.index(PLOTS_HEADING) < text.index(SPECS_HEADING)


def test_landing_text_has_no_plots_block_without_drawable_plots() -> None:
    text = landing_text(_project(networks=[_network()], specs=specs_scaffold(None)))

    assert PLOTS_HEADING not in text


def test_landing_text_without_networks_or_specs() -> None:
    text = landing_text(_project())

    assert "- none yet" in text
    assert "specs.yaml not readable" in text
    assert text.rstrip("\n").endswith(STATE_EMPTY)


# --- the prompt -----------------------------------------------------------------


async def _instructions(deps: TurnDeps) -> str:
    seen: dict[str, object] = {}

    def capture(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen["instructions"] = messages[-1].instructions
        return ModelResponse(parts=[TextPart("ok")])

    await tools.agent.run("hi", deps=deps, model=FunctionModel(capture))
    return str(seen["instructions"])


async def test_bobs_prompt_is_identity_rules_landing_then_the_sessions_own() -> None:
    project = _project(networks=[_network()], specs=SPECS, workflow_status="ready")
    deps = bare_deps(
        project=project,
        instructions="Answer in German.",
        study_type="capacity-expansion",
    )

    text = await _instructions(deps)

    project_sentence = project_instructions_text(
        __import__("pathlib").Path(project.workdir), project.workflow_url, "ready"
    ).strip("\n")
    order = [
        text.index(BOB.strip("\n")),
        text.index(KNOWLEDGE_RULES.strip("\n")),
        text.index(BOB_METHOD.strip("\n")),
        text.index(TREE.render("skill-catalog")),
        text.index(project_sentence),
        text.index(LANDING_HEADING),
        text.index("'Capacity expansion' tile"),
        text.index("Answer in German."),
    ]
    assert order == sorted(order)


async def test_bob_without_a_study_type_carries_no_tile_block() -> None:
    deps = bare_deps(
        project=_project(networks=[], specs=SPECS),
    )

    text = await _instructions(deps)

    assert "tile" not in text


async def test_bob_without_a_project_carries_no_landing_block() -> None:
    deps = bare_deps()

    text = await _instructions(deps)

    assert LANDING_HEADING not in text
    assert text.startswith(BOB.strip("\n"))


def test_bob_carries_the_knowledge_rules_and_offers_the_skills() -> None:
    assert KNOWLEDGE_RULES in INSTRUCTIONS
    assert STUDY_BODY not in INSTRUCTIONS
    assert "PyPSA study consultant" not in INSTRUCTIONS
    assert "`study` builds a runnable study" in " ".join(INSTRUCTIONS.split())


def test_bobs_text_is_under_the_line_budget() -> None:
    assert INSTRUCTIONS.count("\n") < 120


async def test_every_bob_tool_mention_is_one_bob_can_call() -> None:
    """At his widest (project, exec, post-oracle, knowledge) every backticked
    tool in Bob's text is a tool the model can call."""
    deps = bare_deps(
        exec_config=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="x",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=_project(stage="post-oracle"),
        knowledge=KnowledgeConfig(root="/nonexistent/knowledge"),
    )

    visible = await tool_names(deps, skills=())

    # The root names skill tools too, checked in test_agent_composition.py.
    own = backticked_tool_mentions(INSTRUCTIONS) - backticked_tool_mentions(TREE.system)
    assert own <= visible, own - visible


async def test_the_figure_notice_shows_only_when_figures_are_possible() -> None:
    notice = "The app may attach one results figure beneath your reply"
    assert notice in await _instructions(bare_deps(figures_possible=True))
    assert notice not in await _instructions(bare_deps())
