"""The bundle reviewer subagent: a fresh read of the study's bundle before submit."""

import json
from dataclasses import dataclass
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from knowledge import CarrierBook
from pypsa_app.backend.agent import (
    calls,
    effects,
    exec_tools,
    knowledge_tools,
    study_tools,
)
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.subagents import (
    Brief,
    BriefRefused,
    RegisteredSubagent,
    ReviewTarget,
    SubagentDeps,
    define,
    register,
)
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.study import Bundle, BundleReview, NotReviewable, Verdict
from pypsa_app.backend.services.study import edit
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.review import bundle_hash, fold_for_review


@dataclass(frozen=True)
class _Material:
    """What the brief is built from, read in one transaction."""

    study_id: Any
    specs: dict[str, Any]
    bundle: dict[str, Any]
    verdict_lines: list[str]


def _verdict_lines(verdict: Verdict | None) -> list[str]:
    """Every fail and warn finding of `verdict` as '[LEVEL] code: msg'."""
    if verdict is None:
        return []
    return [
        f"[{finding.level.upper()}] {finding.code}: {finding.msg}"
        for finding in verdict.findings
        if finding.level in ("fail", "warn")
    ]


def _cited_ids(specs: dict[str, Any], bundle: dict[str, Any]) -> list[str]:
    """The topic card and every change's book/card the bundle leans on."""
    ids: list[str] = []
    topic = (specs.get("topic_card") or {}).get("value")
    if topic:
        ids.append(f"topic_card: {topic}")
    for change in Bundle.model_validate(bundle).changes:
        cited = change.justified_by
        line = f"{change.key}: {cited.book}/{cited.card}"
        if line not in ids:
            ids.append(line)
    return ids


def _read_material(db: Any, session: Any) -> _Material | None:
    study = open_study_of(db, session.id)
    if study is None or study.bundle is None:
        return None
    checked = edit.check_study(db, session)
    return _Material(
        study_id=study.id,
        specs=dict(study.specs or {}),
        bundle=study.bundle,
        verdict_lines=[
            *_verdict_lines(checked.specs),
            *_verdict_lines(checked.bundle),
        ],
    )


def _section(title: str, body: str) -> str:
    return f"## {title}\n{body}"


async def build_brief(ctx: RunContext[TurnDeps], prose: str) -> Brief:
    """The reviewer's brief from the open study, hashed as the reviewer sees it."""
    try:
        material = await calls.call(
            ctx.deps,
            lambda db, _access: _read_material(db, calls.session_of(db, ctx.deps)),
            action="review_bundle",
            write=False,
        )
    except CallError as e:
        raise BriefRefused(str(e)) from e
    if material is None:
        msg = "no bundle to review: write the bundle first"
        raise BriefRefused(msg)
    question = (material.specs.get("question") or {}).get("value", "")
    settled = "\n".join(
        f"- {key}: {json.dumps(entry.get('value'))} ({entry.get('why', '')})"
        for key, entry in material.specs.items()
    )
    verdict = "\n".join(material.verdict_lines) or "no fail or warn findings"
    text = "\n\n".join(
        [
            _section("Question and settled specs", f"{question}\n{settled}"),
            _section("Bundle", json.dumps(material.bundle, indent=2, sort_keys=True)),
            _section("check_study verdict", verdict),
            _section(
                "Cited ids", "\n".join(_cited_ids(material.specs, material.bundle))
            ),
            f"Primary's note:\n{prose}",
        ]
    )
    return Brief(
        text,
        review_target=ReviewTarget(material.study_id, bundle_hash(material.bundle)),
    )


bundle_reviewer_toolset: FunctionToolset[SubagentDeps] = FunctionToolset(
    id="bundle_reviewer"
)
reviewer_knowledge_toolset: FunctionToolset[SubagentDeps] = FunctionToolset(
    id="bundle_reviewer_knowledge"
)


async def _has_knowledge(
    ctx: RunContext[SubagentDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """The card readers show only when the turn has a knowledge handle."""
    return tool_def if ctx.deps.turn.knowledge is not None else None


@effects.tool(bundle_reviewer_toolset, touches=frozenset())
async def read_file(ctx: RunContext[SubagentDeps], path: str) -> str:
    """Read a project-dir file."""
    return await exec_tools.read_file_impl(ctx.deps.turn, path)


@effects.tool(bundle_reviewer_toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[SubagentDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir (git grep, ls, cat)."""
    return await exec_tools.run_shell_impl(ctx.deps.turn, command)


@effects.tool(bundle_reviewer_toolset, touches=frozenset())
async def dry_run(ctx: RunContext[SubagentDeps]) -> dict[str, Any]:
    """Dry-run snakemake on the study's bundle, folded onto the workflow config."""
    deps = ctx.deps.turn
    try:
        folded = await calls.call(
            deps,
            lambda db, access: fold_for_review(db, access, calls.session_of(db, deps)),
            action="review_dry_run",
            write=True,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    if folded.fails:
        return {"error": folded.fails}
    return await exec_tools.dry_run_impl(deps, folded.targets, folded.configfile)


@effects.tool(reviewer_knowledge_toolset, touches=frozenset(), prepare=_has_knowledge)
async def get_topic_card(
    ctx: RunContext[SubagentDeps], topic_id: str
) -> dict[str, Any]:
    """Open one topic card by id."""
    return await knowledge_tools.get_topic_card_impl(ctx.deps.turn, topic_id)


@effects.tool(reviewer_knowledge_toolset, touches=frozenset(), prepare=_has_knowledge)
async def get_carrier(
    ctx: RunContext[SubagentDeps], carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """Fetch one carrier by id."""
    return await knowledge_tools.get_carrier_impl(ctx.deps.turn, carrier_id, book)


@effects.tool(reviewer_knowledge_toolset, touches=frozenset(), prepare=_has_knowledge)
async def get_method(ctx: RunContext[SubagentDeps], method_id: str) -> dict[str, Any]:
    """Fetch one analysis method's spec by id."""
    return await knowledge_tools.get_method_impl(ctx.deps.turn, method_id)


BUNDLE_REVIEWER: RegisteredSubagent[BundleReview | NotReviewable] = define(
    TREE,
    "bundle_reviewer",
    output_type=[BundleReview, NotReviewable],
    toolsets=[bundle_reviewer_toolset, reviewer_knowledge_toolset],
    requires=(exec_tools.available, study_tools.available),
    brief=build_brief,
)
register(BUNDLE_REVIEWER)
