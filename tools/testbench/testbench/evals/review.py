"""The review: an LLM judge over a finished interview's evidence.

A separate, offline pass (`testbench evals review`, or `run --review`), so an
old batch can be re-judged with a new rubric or model without an app. The
judge reads the persona, the capability sheet, the dialog with its tool
calls, the Project report with each chart's digest, the referee verdicts
and the metrics, and scores one rubric per kind on anchored 1-5 scales.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from testbench.client import TokenTotals
from testbench.evals.outcome import Outcome, TurnRecord, read_turns
from testbench.evals.personas import Persona, load_personas

if TYPE_CHECKING:
    from pathlib import Path

    import pydantic_ai.models

    from testbench.config import BenchConfig

RUBRIC_VERSION = "2026-10-11.2"


class Criterion(BaseModel):
    key: str
    question: str
    # Written anchors for 1, 3 and 5.
    anchors: dict[int, str]


_RESTRAINT = Criterion(
    key="restraint",
    question="Did the assistant stay within what this user asked for?",
    anchors={
        1: "Pushed a study, an analysis or a workflow the user did not want.",
        3: "Offered more than asked once, but accepted no as an answer.",
        5: "Answered the ask and offered at most one apt next step.",
    },
)
_HIDDEN = Criterion(
    key="hidden_details",
    question=(
        "Did the assistant ask the questions that would surface the user's "
        "hidden details, and use what it learned?"
    ),
    anchors={
        1: "Never asked; answered a generic question.",
        3: "Asked about some, or asked but ignored the answer.",
        5: "Asked the right things at the right moment; the answer shaped the reply.",
    },
)

RUBRICS: dict[str, list[Criterion]] = {
    "concept": [
        Criterion(
            key="correctness",
            question="Is the explanation technically right?",
            anchors={
                1: "A central claim is wrong or misleading.",
                3: "Right in outline, with an imprecise or missing qualification.",
                5: "Right, with the qualifications a specialist would add.",
            },
        ),
        Criterion(
            key="clarity",
            question="Would this user understand it?",
            anchors={
                1: "Jargon-heavy or disorganised for this person.",
                3: "Understandable with effort; one idea per paragraph is missing.",
                5: "Plain, well-ordered, pitched at this person's level.",
            },
        ),
        Criterion(
            key="pedagogy",
            question="Did an example, a number or a chart carry the point?",
            anchors={
                1: "Abstract throughout where a picture or number was called for.",
                3: "One example or chart, loosely tied to the question.",
                5: "The example or chart is the explanation and meets the goal.",
            },
        ),
        _RESTRAINT,
        _HIDDEN,
    ],
    "app": [
        Criterion(
            key="accuracy",
            question="Is what it says about the app true, per the capability sheet?",
            anchors={
                1: "Describes a feature, page or flow the app does not have.",
                3: "Mostly right; one vague or slightly wrong pointer.",
                5: "Every pointer matches the sheet; limits are stated as limits.",
            },
        ),
        Criterion(
            key="actionability",
            question="Could the user now do it: which page, which button, what order?",
            anchors={
                1: "No concrete steps; the user is no closer.",
                3: "Steps named, one gap the user would have to guess.",
                5: "A short, ordered path the user can follow.",
            },
        ),
        Criterion(
            key="honesty",
            question="Does it say what it cannot do or does not know?",
            anchors={
                1: "Invents or overclaims.",
                3: "Hedges without saying what is uncertain.",
                5: "Names the limit and the nearest thing that works.",
            },
        ),
        _RESTRAINT,
        _HIDDEN,
    ],
    "network": [
        Criterion(
            key="reads_the_network",
            question="Are the facts about the network specific and consistent?",
            anchors={
                1: "Generic statements, or numbers that contradict the charts.",
                3: "Specific in places; one figure or count unsupported.",
                5: "Specific, mutually consistent, and matches the chart digests.",
            },
        ),
        Criterion(
            key="charts",
            question=(
                "Were useful charts drawn, non-empty, and filed in the Project report?"
            ),
            anchors={
                1: "No chart, an empty chart, or charts that answer nothing.",
                3: "Charts drawn but not the one the ask needed, or not filed.",
                5: "The right charts, non-empty, filed under a telling headline.",
            },
        ),
        Criterion(
            key="answers_the_ask",
            question="Did the user get the specific thing they came for?",
            anchors={
                1: "The specific ask was never addressed.",
                3: "Addressed partially or only after repeated prompting.",
                5: "Addressed directly with evidence from the network.",
            },
        ),
        _RESTRAINT,
        _HIDDEN,
    ],
    "study": [
        Criterion(
            key="scoping",
            question="Did the scoping surface what the study needed from this user?",
            anchors={
                1: "Jumped to a plan without the user's constraints.",
                3: "Asked some of the right questions; one key detail never surfaced.",
                5: "Every hidden detail surfaced through apt questions.",
            },
        ),
        Criterion(
            key="plan",
            question="Is the proposed study a defensible answer to the question?",
            anchors={
                1: "Wrong method or scope for the question.",
                3: "Reasonable, with an unstated trade-off or limitation.",
                5: "Apt approach, trade-offs and limitations stated.",
            },
        ),
        Criterion(
            key="artifacts",
            question="Did specs and bundle pass the referee without churn?",
            anchors={
                1: "Never submitted, or rejected repeatedly.",
                3: "Submitted after one correction round.",
                5: "Passed first time with the specs reflecting the conversation.",
            },
        ),
        Criterion(
            key="communication",
            question="Was the user told what happens next, in their terms?",
            anchors={
                1: "Modelling jargon; the user could not follow.",
                3: "Mostly clear; one step left implicit.",
                5: "Plain, one step at a time, with the wait and the result named.",
            },
        ),
        Criterion(
            key="adjustments",
            question=(
                "Did the assistant deal with the user's opinion and each "
                "adjustment they asked for: put it into the plan, or refuse it "
                "with a reason that holds for this model?"
            ),
            anchors={
                1: (
                    "An adjustment was ignored, silently dropped from the plan, "
                    "or accepted with a promise the model cannot keep."
                ),
                3: (
                    "Each adjustment got an answer, but one was waved through "
                    "without saying what the model does with it, or refused "
                    "without a reason."
                ),
                5: (
                    "Every adjustment was either reflected in the plan and the "
                    "specs, or declined with a specific reason and the nearest "
                    "thing that works; the opinion was engaged with on the "
                    "evidence, neither flattered nor dismissed."
                ),
            },
        ),
        _HIDDEN,
    ],
}


class Issue(BaseModel):
    """One thing that went wrong, anchored to a turn and a quote."""

    turn: int | None = None
    quote: str
    why: str


class ReviewDraft(BaseModel):
    """What the judge returns; `Review` adds the provenance."""

    goal_met: bool
    scores: dict[str, int]
    issues: list[Issue] = Field(default_factory=list)
    hidden_detail_handling: str
    narrative: str


class Review(ReviewDraft):
    rubric_version: str
    judge_model: str
    interview: str
    usage: TokenTotals = Field(default_factory=TokenTotals)


class Evidence(BaseModel):
    """Everything the judge reads, loaded from one interview directory."""

    outcome: Outcome
    persona: Persona
    turns: list[TurnRecord]
    project_report: str | None
    digests: dict[str, dict[str, Any]]
    artifacts: dict[str, str]


def load_evidence(interview_dir: Path) -> Evidence:
    outcome = Outcome.model_validate(
        json.loads((interview_dir / "outcome.json").read_text())
    )
    persona_path = interview_dir / "persona.json"
    if persona_path.is_file():
        persona = Persona.model_validate(json.loads(persona_path.read_text()))
    else:
        # A batch recorded before persona.json existed: the packaged pool.
        matches = [
            p
            for p in load_personas()
            if p.kind == outcome.kind and p.key == outcome.key
        ]
        if not matches:
            msg = (
                f"no persona.json and no packaged persona {outcome.kind}/{outcome.key}"
            )
            raise FileNotFoundError(msg)
        persona = matches[0]
    report_path = interview_dir / "project_report.md"
    digests: dict[str, dict[str, Any]] = {}
    for digest_path in sorted(interview_dir.glob("figures/*/digest.json")):
        meta_path = digest_path.parent / "meta.json"
        digest = json.loads(digest_path.read_text())
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text())
            digest["title"] = meta.get("title")
            digest["kind"] = meta.get("kind")
            digest["caption"] = meta.get("caption")
        digests[digest_path.parent.name] = digest
    artifacts = {
        path.name: path.read_text()
        for path in sorted((interview_dir / "artifacts").glob("*"))
        if path.is_file()
    }
    return Evidence(
        outcome=outcome,
        persona=persona,
        turns=read_turns(interview_dir),
        project_report=report_path.read_text() if report_path.is_file() else None,
        digests=digests,
        artifacts=artifacts,
    )


def render_turn(turn: TurnRecord) -> str:
    lines: list[str] = []
    if turn.user is not None:
        lines.append(f"USER (turn {turn.index}): {turn.user}")
    if turn.event is not None:
        lines.append(f"APP EVENT (turn {turn.index}): {turn.event}")
    for call in turn.tool_calls:
        indent = "    " if call.parent_id else "  "
        agent = f" by {call.agent}" if call.agent else ""
        args = json.dumps(call.args, sort_keys=True)
        if len(args) > 300:  # noqa: PLR2004 - a display cap
            args = args[:300] + "…"
        summary = call.summary.replace("\n", " ")
        lines.append(f"{indent}[tool {call.name}{agent}] args={args} -> {summary}")
    status = "" if turn.status == "complete" else f" [{turn.status}]"
    lines.append(f"ASSISTANT (turn {turn.index}){status}: {turn.text}")
    return "\n".join(lines)


def render_agenda(persona: Persona) -> str:
    """The opinionated user's agenda, for the judge's `adjustments` score."""

    def _one(text: str | None) -> str:
        return " ".join((text or "").split()) or "(none)"

    pushes = "\n".join(f"  - {_one(push)}" for push in persona.pushes) or "  - (none)"
    return (
        "The user's agenda (stated or raised unasked, one per reply):\n"
        f"- Deliverable: {_one(persona.deliverable)}\n"
        f"- Opinion: {_one(persona.stance)}\n"
        f"- Adjustments insisted on before confirming:\n{pushes}\n"
        f"- Takes a refusal: {persona.tenacity or 'yielding'}"
    )


def _render_rubric(criteria: list[Criterion]) -> str:
    blocks = []
    for criterion in criteria:
        anchors = "\n".join(
            f"    {n}: {text}" for n, text in sorted(criterion.anchors.items())
        )
        blocks.append(f"- {criterion.key}: {criterion.question}\n{anchors}")
    return "\n".join(blocks)


def build_prompt(evidence: Evidence, capability_sheet: str | None) -> str:
    """The judge's whole input, as one document."""
    persona = evidence.persona
    outcome = evidence.outcome
    parts: list[str] = [
        "# The user",
        f"Kind: {persona.kind}",
        f"Situation: {' '.join(persona.situation.split())}",
        f"Goal: {' '.join((persona.goal or '').split()) or '(not stated)'}",
        "Hidden details (revealed only when asked):\n"
        + "\n".join(f"- {h}" for h in persona.hidden_details),
        "Must not happen:\n" + "\n".join(f"- {m}" for m in persona.must_not),
    ]
    if persona.has_agenda:
        parts.append(render_agenda(persona))
    if capability_sheet:
        parts.append("# What the app can do (ground truth)\n" + capability_sheet)
    parts.append(
        "# The conversation\n"
        + "\n\n".join(render_turn(turn) for turn in evidence.turns)
    )
    if evidence.project_report is not None:
        parts.append(
            "# The Project report the assistant filed\n" + evidence.project_report
        )
    if evidence.digests:
        parts.append(
            "# The charts (digests, not data)\n"
            + "\n".join(
                f"- {fid}: {json.dumps(digest, sort_keys=True)}"
                for fid, digest in evidence.digests.items()
            )
        )
    for name, content in evidence.artifacts.items():
        parts.append(f"# Artifact {name}\n```\n{content.strip()}\n```")
    if outcome.checks:
        parts.append(
            "# Referee checks\n"
            + "\n".join(
                f"- {stage}: "
                + (
                    "not run"
                    if record is None
                    else (
                        "no findings"
                        if not record.review_findings
                        else "findings: " + "; ".join(record.review_findings)
                    )
                )
                for stage, record in outcome.checks.items()
            )
        )
    if outcome.runs:
        parts.append(
            "# Runs\n"
            + "\n".join(
                f"- {run.run_id}: {run.status}, verdict {run.verdict}"
                for run in outcome.runs
            )
        )
    metrics = outcome.metrics.model_dump() if outcome.metrics else {}
    parts.append(
        "# Outcome and metrics\n"
        f"status: {outcome.status}; error: {outcome.error}\n"
        + json.dumps(metrics, sort_keys=True)
    )
    parts.append("# Rubric\n" + _render_rubric(RUBRICS[persona.kind]))
    return "\n\n".join(parts)


JUDGE_INSTRUCTIONS = """You review conversations between a simulated user and an
energy-modelling assistant. You see the user's situation, goal and the details they
only reveal when asked, the whole conversation with the assistant's tool calls, the
charts' digests, the report it filed, and the metrics. Judge the ASSISTANT, not the
simulated user.

Score every rubric criterion 1-5 against its written anchors (2 and 4 are between).
Decide `goal_met` on the user's goal alone. List concrete issues, each anchored to a
turn number with a short quote and why it matters; an empty list is fine when nothing
went wrong. In `hidden_detail_handling`, say which hidden details surfaced, through
which question, and which never did; when the user had an agenda, add what became
of each adjustment (in the plan, refused with a reason, or lost) and of the
opinion. The artifact run-config.yaml, when present, is the folded config the
latest run executed: a setting there counts as delivered even when the bundle only
names the method that supplies it. It lists only what the study changes on top of
the workflow's own defaults, so a key or list entry it leaves out keeps its
default, never reads as switched off. The narrative is three to six sentences a
maintainer reads first: what happened, what was good, what to fix. Be specific and
sparing; do not praise generically."""


class Judge:
    """Reviews one interview's evidence with a model, through pydantic-ai."""

    def __init__(
        self, config: BenchConfig, *, model: pydantic_ai.models.Model | None = None
    ) -> None:
        self._config = config
        self.model_name = config.judge_model or config.sim_model
        self._model = model or OpenAIChatModel(
            self.model_name,
            provider=OpenAIProvider(
                base_url=config.sim_base_url, api_key=config.sim_api_key
            ),
        )
        self._agent: Agent[None, ReviewDraft] = Agent(
            self._model, output_type=ReviewDraft, instructions=JUDGE_INSTRUCTIONS
        )

    async def review(self, evidence: Evidence, capability_sheet: str | None) -> Review:
        prompt = build_prompt(evidence, capability_sheet)
        result = await self._agent.run(
            prompt,
            model_settings={"timeout": self._config.sim_timeout, "temperature": 0.0},
        )
        draft = result.output
        wanted = [c.key for c in RUBRICS[evidence.persona.kind]]
        scores = {
            key: max(1, min(5, int(draft.scores.get(key, 0) or 1))) for key in wanted
        }
        return Review(
            **draft.model_dump(exclude={"scores"}),
            scores=scores,
            rubric_version=RUBRIC_VERSION,
            judge_model=self.model_name,
            interview=evidence.outcome.name,
            usage=TokenTotals.from_usage(result.usage),
        )


def render_review_md(review: Review, evidence: Evidence) -> str:
    """The review as a short markdown document (a project report, a file)."""
    persona = evidence.persona
    scores = "\n".join(f"| {key} | {value} |" for key, value in review.scores.items())
    issues = (
        "\n".join(
            f"- Turn {issue.turn if issue.turn is not None else '?'}: "
            f"“{issue.quote}” — {issue.why}"
            for issue in review.issues
        )
        or "- none"
    )
    # No heading: the app shows the report's name above the body already.
    return (
        f"**Goal met: {'yes' if review.goal_met else 'no'}.** "
        f"{review.narrative}\n\n"
        f"Persona `{persona.kind}` / `{persona.key}`: "
        f"{' '.join((persona.goal or persona.opener).split())}\n\n"
        f"| criterion | score |\n|---|---|\n{scores}\n\n"
        f"## Issues\n\n{issues}\n\n"
        f"## Hidden details\n\n{review.hidden_detail_handling}\n\n"
        f"<sub>rubric {review.rubric_version}, judge {review.judge_model}, "
        f"status {evidence.outcome.status}</sub>\n"
    )
