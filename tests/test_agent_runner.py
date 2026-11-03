"""The Runner: reads the specs and the cards, writes bundle.yaml, previews the fold.

The Runner's model is scripted; the artifact and preview services are
stubbed, the cards come from the fixture knowledge tree. The
consultant's `compile_bundle` tool is exercised through the outer agent with
the Runner overridden.
"""

import asyncio
import json
from pathlib import Path

import pytest
import yaml
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from pypsa_app.backend.agent import tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.diagnostician import Fix
from pypsa_app.backend.agent.events import TurnEvent
from pypsa_app.backend.agent.nested_agents import SUBAGENTS
from pypsa_app.backend.agent.runner import (
    RUNNER_INSTRUCTIONS,
    BundleBrief,
    BundleFailure,
    RunnerDeps,
    preview_submission_impl,
    run_runner,
    runner_agent,
)
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.schemas.turn import KnowledgeConfig, ProjectDirInfo, Stage
from pypsa_app.backend.services.agent import artifacts, bundle_actions
from pypsa_app.backend.services.agent.results import AgentBundlePreviewResponse
from tests.helpers.agent import deps_for, tool_calls
from tests.helpers.agent_services import stub_service

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

# The fixture wind card carries an earth section, so a specs settling
# pypsa-earth proves the model flows from the specs into the card tools.
SPECS = """\
schema_version: "1"
keys:
  question: {value: "How much onshore wind does Germany build?", why: "as asked"}
  model: {value: pypsa-earth, why: "the fixture wind card has an earth section"}
  countries: {value: [DE], why: "narrowed to Germany"}
  topic_card: {value: alpha, why: "the one topic"}
  carriers: {value: [wind], why: "the technology at stake"}
  methods: {value: [flat], why: "the comparison the topic names"}
  notes: {value: ["keep the wind land-use density at the model default"], why: "agreed"}
  scenarios:
    value:
      - {name: reference, varies: "as shipped"}
      - {name: dense-wind, varies: "doubles the onshore wind density"}
    why: "the sensitivity the user asked for"
"""

BUNDLE_ONE = {
    "schema_version": "1",
    "problem": "How much onshore wind does Germany build?",
    "model": "pypsa-earth",
    "version_anchor": {"ref": "abc123", "date": "2026-01-01"},
    "methods": ["flat"],
    "iterations": [
        {
            "id": 1,
            "trigger": {"kind": "initial"},
            "changes": [
                {
                    "kind": "config",
                    "payload": {"key": "countries", "value": ["DE"]},
                    "justified_by": {
                        "book": "specs",
                        "card": "countries",
                        "rung": "L0",
                    },
                }
            ],
            "scenarios": [
                {"name": "reference", "changes": []},
                {
                    "name": "dense-wind",
                    "changes": [
                        {
                            "kind": "config",
                            "payload": {
                                "key": "renewable.onwind.capacity_per_sqkm",
                                "value": 6,
                            },
                            "justified_by": {
                                "book": "generation_conversion",
                                "card": "wind",
                                "rung": "L1",
                            },
                        }
                    ],
                },
            ],
            "extraction": [],
            "run": None,
        }
    ],
}

PASS_VERDICT = {
    "checker": "bundle",
    "findings": [{"level": "pass", "code": "frame-ok", "msg": "ok"}],
}
FAIL_VERDICT = {
    "checker": "bundle",
    "findings": [
        {
            "level": "fail",
            "code": "frame-missing",
            "msg": "specs key 'countries' is settled but the bundle sets none",
        }
    ],
}
PREVIEW = {
    "passed": True,
    "findings": [{"level": "warn", "code": "not-in-levers", "msg": "x"}],
    "submission": 1,
    "model": "pypsa-earth",
    "run_names": ["reference", "dense-wind"],
    "config_text": "run:\n  name: [reference, dense-wind]\n",
    "scenarios_text": "reference: {}\ndense-wind:\n  renewable: {}\n",
    "targets": ["results/reference/networks/solved_2040.nc"],
    "verify": {"reference": [{"stage": "solved", "path": "x"}]},
    "shared_resources": {
        "policy": False,
        "exclude": [],
        "reason": "each scenario builds its own resources: renewable.onwind...",
        "unshared_keys": ["renewable.onwind.capacity_per_sqkm"],
    },
    "snakemake_args": ["--cores", "1"],
}


@pytest.fixture
def deps(engine_db) -> TurnDeps:
    deps = deps_for(
        engine_db,
        # The study skill in effect: compile_bundle is the study's.
        skills={"study"},
        project=ProjectDirInfo(
            project_id=PROJECT_ID,
            workdir=f"/nonexistent/projects/{PROJECT_ID}",
            stage="pre-bundle",
        ),
        knowledge=KnowledgeConfig(root=str(KNOWLEDGE_ROOT)),
        events=asyncio.Queue(),
    )
    # The dispatch guards on a configured model; the overrides below mean
    # it is never called.
    deps.model = object()  # type: ignore[assignment]
    return deps


def _last_part(messages, tool_name: str, part_type: type):
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, part_type) and part.tool_name == tool_name:
                return part
    return None


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _call(tool: str, **args: object) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool_name=tool, args=args)])


def _drain(deps: TurnDeps) -> list[TurnEvent]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return events


class _Services:
    """What the stubbed artifact services were asked to write and edit."""

    def __init__(self) -> None:
        self.writes: list[str] = []
        self.edits: list[tuple[str, str]] = []


def _stub_preview(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returns: dict | None = None,
    raises: BaseException | None = None,
) -> None:
    stub_service(
        monkeypatch,
        bundle_actions,
        "preview_session_bundle",
        returns=None
        if returns is None
        else AgentBundlePreviewResponse.model_validate(returns),
        raises=raises,
    )


def _stub_services(
    monkeypatch: pytest.MonkeyPatch,
    *,
    bundle: dict | None = None,
    write_verdict: dict = PASS_VERDICT,
) -> _Services:
    """The Runner's artifact reads, writes and edits and the preview, at the
    services its tools call; the stage read stays real."""
    seen = _Services()

    def read(_session: object, name: str) -> str:
        if name == "specs.yaml":
            return SPECS
        if bundle is None:
            raise DomainError("bundle.yaml does not exist yet", status_code=422)
        return yaml.safe_dump(bundle)

    def write(_access, _session, name: str, content: str, _stage=None) -> Verdict:
        assert name == "bundle.yaml"
        seen.writes.append(content)
        return Verdict.model_validate(write_verdict)

    def edit(_access, _session, name: str, old: str, new: str, _stage=None):
        assert name == "bundle.yaml"
        seen.edits.append((old, new))
        return Verdict.model_validate(PASS_VERDICT)

    monkeypatch.setattr(artifacts, "read_artifact", read)
    monkeypatch.setattr(artifacts, "write_artifact", write)
    monkeypatch.setattr(artifacts, "edit_artifact", edit)
    _stub_preview(monkeypatch, returns=PREVIEW)
    return seen


BRIEF_ONE = {
    "iteration": 1,
    "trigger": "initial",
    "frame": ["Germany only"],
    "common_changes": [],
    "scenarios": [
        {"name": "reference", "changes": []},
        {
            "name": "dense-wind",
            "changes": [
                (
                    "onshore wind density 6 MW/km2 (cites generation_conversion/wind "
                    "L1): the sensitivity"
                )
            ],
        },
    ],
    "methods": ["flat"],
    "notes_handled": [
        (
            "keep the wind land-use density at the model default -> the reference "
            "keeps it, only dense-wind moves it"
        )
    ],
    "targets": ["results/reference/networks/solved_2040.nc"],
    "sharing_policy": "false",
    "sharing_reason": "renewable.onwind is read before the scenarios split",
    "open_findings": ["[WARN] not-in-levers: x"],
    "plain_summary": "Two cases: as shipped, and denser onshore wind.",
}


async def test_reads_the_specs_and_cards_writes_the_bundle_and_previews(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = _stub_services(monkeypatch)
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            prompt = str(messages[0].parts[-1].content)
            assert prompt.startswith("Purpose: initial\n")
            assert "Brief from the consultant" in prompt
            return _call("read_artifact", name="specs.yaml")
        if calls["n"] == 2:
            return _call("get_carrier", carrier_id="wind")
        if calls["n"] == 3:
            seen["carrier"] = _last_part(
                messages, "get_carrier", ToolReturnPart
            ).content
            return _call("get_method", method_id="flat")
        if calls["n"] == 4:
            seen["method"] = _last_part(messages, "get_method", ToolReturnPart).content
            return _call("write_bundle", content=yaml.safe_dump(BUNDLE_ONE))
        if calls["n"] == 5:
            seen["write"] = _last_part(messages, "write_bundle", ToolReturnPart).content
            return _call("preview_submission")
        seen["preview"] = _last_part(
            messages, "preview_submission", ToolReturnPart
        ).content
        return _final(info, "BundleBrief", BRIEF_ONE)

    with runner_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_runner(
            deps,
            brief="The user wants to see what denser onshore wind does.",
            usage=RunUsage(),
            parent_id="compile-1",
        )

    assert isinstance(outcome, BundleBrief)
    assert outcome.iteration == 1
    assert outcome.sharing_policy == "false"
    assert outcome.notes_handled[0].startswith("keep the wind land-use density")
    # The model came from the specs: the earth section of the wind card.
    assert seen["carrier"]["book"] == "generation_conversion"
    assert seen["carrier"]["section"]["out_of_box"]["covers"].startswith(
        "Offshore AC and DC are not split"
    )
    assert seen["method"]["id"] == "flat"
    assert seen["write"]["verdict"] == PASS_VERDICT
    assert seen["preview"]["run_names"] == ["reference", "dense-wind"]
    assert seen["preview"]["shared_resources"]["policy"] is False
    assert seen["preview"]["fix"] == []
    written = yaml.safe_load(routes.writes[0])
    assert written["iterations"][0]["trigger"] == {"kind": "initial"}
    assert written["iterations"][0]["changes"][0]["justified_by"] == {
        "book": "specs",
        "card": "countries",
        "rung": "L0",
    }
    assert [s["name"] for s in written["iterations"][0]["scenarios"]] == [
        "reference",
        "dense-wind",
    ]
    assert routes.edits == []
    runner = [c for c in tool_calls(_drain(deps)) if c.agent == "runner"]
    assert [c.name for c in runner] == [
        "read_artifact",
        "get_carrier",
        "get_method",
        "write_bundle",
        "preview_submission",
    ]
    assert all(c.parent_id == "compile-1" for c in runner)


async def test_a_failing_verdict_is_worked_down_with_an_edit(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = _stub_services(monkeypatch, write_verdict=FAIL_VERDICT)
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("read_artifact", name="specs.yaml")
        if calls["n"] == 2:
            return _call("write_bundle", content="schema_version: '1'\n")
        if calls["n"] == 3:
            seen["write"] = _last_part(messages, "write_bundle", ToolReturnPart).content
            return _call(
                "edit_bundle",
                old_string="changes: []",
                new_string="changes:\n  - kind: config",
            )
        seen["edit"] = _last_part(messages, "edit_bundle", ToolReturnPart).content
        return _final(info, "BundleBrief", BRIEF_ONE)

    with runner_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_runner(deps, brief="b", usage=RunUsage())

    assert isinstance(outcome, BundleBrief)
    assert seen["write"]["verdict"] == FAIL_VERDICT
    assert seen["edit"]["verdict"] == PASS_VERDICT
    assert routes.edits == [("changes: []", "changes:\n  - kind: config")]


async def test_the_preview_carries_the_gates_remaining_fail_lines(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = {
        "passed": False,
        "findings": [
            {"level": "fail", "code": "run-key-reserved", "msg": "1/0: 'run.name'"}
        ],
    }
    _stub_preview(monkeypatch, returns=refused)

    body = await preview_submission_impl(deps)

    assert body["passed"] is False
    assert body["fix"] == ["[FAIL] run-key-reserved: 1/0: 'run.name'"]


async def test_the_preview_surfaces_a_refusal(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_preview(
        monkeypatch,
        raises=DomainError("bundle.yaml does not exist yet", status_code=422),
    )

    assert await preview_submission_impl(deps) == {
        "error": "bundle.yaml does not exist yet"
    }


async def test_the_preview_surfaces_an_unexpected_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_preview(monkeypatch, raises=OSError("boom"))

    result = await preview_submission_impl(deps)

    assert "error" in result


async def test_a_fix_iteration_appends_a_result_observation(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = _stub_services(monkeypatch, bundle=BUNDLE_ONE)
    fix = Fix(
        key="renewable.onwind.capacity_per_sqkm",
        old_value="6",
        new_value="4",
        why="the dense case left no eligible land",
    )
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            seen["prompt"] = str(messages[0].parts[-1].content)
            return _call("read_artifact", name="specs.yaml")
        if calls["n"] == 2:
            return _call("read_artifact", name="bundle.yaml")
        if calls["n"] == 3:
            seen["bundle"] = _last_part(
                messages, "read_artifact", ToolReturnPart
            ).content
            second = json.loads(json.dumps(BUNDLE_ONE))
            second["iterations"].append(
                {
                    "id": 2,
                    "trigger": {
                        "kind": "result-observation",
                        "observed": "no eligible land at density 6",
                        "source": RUN_ID,
                    },
                    "changes": [],
                    "scenarios": [
                        {"name": "reference", "changes": []},
                        {
                            "name": "dense-wind",
                            "changes": [
                                {
                                    "kind": "config",
                                    "payload": {
                                        "key": "renewable.onwind.capacity_per_sqkm",
                                        "value": 4,
                                    },
                                    "justified_by": {
                                        "book": "generation_conversion",
                                        "card": "wind",
                                        "rung": "L1",
                                    },
                                }
                            ],
                        },
                    ],
                    "extraction": [],
                    "run": None,
                }
            )
            return _call("write_bundle", content=yaml.safe_dump(second))
        return _final(
            info,
            "BundleBrief",
            {
                **BRIEF_ONE,
                "iteration": 2,
                "trigger": "result-observation",
                "plain_summary": "The dense case now uses 4 MW/km2.",
            },
        )

    with runner_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_runner(
            deps,
            brief="The fix belongs to the dense-wind case.",
            purpose="fix",
            fix=fix,
            source_run_id=RUN_ID,
            usage=RunUsage(),
        )

    assert isinstance(outcome, BundleBrief)
    assert outcome.iteration == 2
    assert outcome.trigger == "result-observation"
    prompt = str(seen["prompt"])
    assert prompt.startswith("Purpose: fix\n")
    assert f"Fix from the diagnostician (run {RUN_ID})" in prompt
    assert "key=renewable.onwind.capacity_per_sqkm" in prompt
    assert "new='4'" in prompt
    assert yaml.safe_load(str(seen["bundle"]))["iterations"][0]["id"] == 1
    written = yaml.safe_load(routes.writes[0])
    assert [it["id"] for it in written["iterations"]] == [1, 2]
    assert written["iterations"][1]["trigger"]["kind"] == "result-observation"
    assert written["iterations"][1]["trigger"]["source"] == RUN_ID


async def test_a_fix_iteration_without_the_fix_never_runs(deps: TurnDeps) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        raise AssertionError("the Runner must not be called")

    with runner_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_runner(deps, brief="b", purpose="fix", usage=RunUsage())

    assert isinstance(outcome, BundleFailure)
    assert "fix" in outcome.error


async def test_a_runner_that_gives_up_returns_the_failure(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_services(monkeypatch)

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(
            info, "BundleFailure", {"error": "settle planning_horizons first"}
        )

    with runner_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_runner(deps, brief="b", usage=RunUsage())

    assert outcome == BundleFailure(error="settle planning_horizons first")


async def test_card_tools_hide_without_a_knowledge_base(deps: TurnDeps) -> None:
    deps.knowledge = None
    model = TestModel(call_tools=[])

    await runner_agent.run("go", deps=RunnerDeps(turn=deps, brief=""), model=model)

    names = {t.name for t in model.last_model_request_parameters.function_tools}
    assert names == {
        "read_artifact",
        "write_bundle",
        "edit_bundle",
        "preview_submission",
        "write_session_file",
        "read_session_file",
    }


async def test_card_tools_show_with_a_knowledge_base(deps: TurnDeps) -> None:
    model = TestModel(call_tools=[])

    await runner_agent.run("go", deps=RunnerDeps(turn=deps, brief=""), model=model)

    names = {t.name for t in model.last_model_request_parameters.function_tools}
    assert {"get_topic_card", "list_carriers", "get_carrier", "get_method"} <= names


# --- the consultant's dispatch -----------------------------------------------


async def _tool_names(deps: TurnDeps) -> set[str]:
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


@pytest.mark.parametrize("stage", ["pre-bundle", "post-oracle"])
async def test_compile_bundle_shows_from_pre_bundle_on(
    deps: TurnDeps, stage: Stage
) -> None:
    assert deps.project is not None
    deps.project.stage = stage

    assert "compile_bundle" in await _tool_names(deps)


async def test_compile_bundle_hidden_at_scoping(deps: TurnDeps) -> None:
    assert deps.project is not None
    deps.project.stage = "scoping"

    assert "compile_bundle" not in await _tool_names(deps)


async def test_compile_bundle_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    assert "compile_bundle" not in await _tool_names(deps)


async def test_compile_bundle_returns_the_brief_and_forwards_the_purpose(
    deps: TurnDeps,
) -> None:
    prompts: list[str] = []

    def runner_fn(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(str(messages[0].parts[-1].content))
        return _final(
            info,
            "BundleBrief",
            {"iteration": 1, "trigger": "initial", "plain_summary": "Written."},
        )

    def consultant_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call(
                "compile_bundle",
                brief="The user wants the denser wind case beside the reference.",
                purpose="sensitivity",
            )
        result = _last_part(messages, "compile_bundle", ToolReturnPart).content
        return ModelResponse(parts=[TextPart(content=json.dumps(result))])

    with (
        runner_agent.override(model=FunctionModel(runner_fn)),
        tools.agent.override(model=FunctionModel(consultant_fn)),
    ):
        run = await tools.agent.run("write the bundle", deps=deps)

    body = json.loads(run.output)
    assert body["iteration"] == 1
    assert body["plain_summary"] == "Written."
    assert body["scenarios"] == []
    assert body["notes_handled"] == []
    assert prompts[0].startswith("Purpose: sensitivity\n")
    assert "denser wind case" in prompts[0]


async def test_compile_bundle_refuses_without_a_model(deps: TurnDeps) -> None:
    deps.model = None

    def consultant_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("compile_bundle", brief="b")
        result = _last_part(messages, "compile_bundle", ToolReturnPart).content
        return ModelResponse(parts=[TextPart(content=json.dumps(result))])

    with tools.agent.override(model=FunctionModel(consultant_fn)):
        run = await tools.agent.run("write the bundle", deps=deps)

    assert json.loads(run.output) == {"error": "No model is configured for this turn."}


def test_the_runner_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["runner"]

    assert spec.agent is runner_agent
    assert spec.source == "src/pypsa_app/backend/agent/context/agents/runner.md"
    assert "run-key-reserved" in spec.instructions
    assert "preview_submission" in spec.instructions
    assert "Never write run.*" in RUNNER_INSTRUCTIONS
    # A derived number is the analyst's; a staged rule never solves.
    assert "never becomes a rule, a script or an extra_target" in RUNNER_INSTRUCTIONS
    assert "A staged rule never\nsolves" in RUNNER_INSTRUCTIONS
    assert "staged-rule-solves" in RUNNER_INSTRUCTIONS
    # A hook constrains n.model; a technology the cards place above L1 is an
    # open finding, and the adjustment carrier is the component attribute.
    assert "never adds a component, a bus or an energy path" in RUNNER_INSTRUCTIONS
    assert "model-extension-needed: <card> <variant>" in RUNNER_INSTRUCTIONS
    assert "never a bus or link name fragment" in RUNNER_INSTRUCTIONS
    for code in ("hook-shape", "hook-adds-components", "adjustment-carrier"):
        assert code in RUNNER_INSTRUCTIONS


def test_bundle_brief_carries_staged_files_as_path_and_origin() -> None:
    brief = BundleBrief.model_validate(
        {**BRIEF_ONE, "staged_files": ["rules/x.smk (methods/x/payload)"]}
    )

    assert brief.staged_files == ["rules/x.smk (methods/x/payload)"]
    assert "stitched_files" not in BundleBrief.model_fields
