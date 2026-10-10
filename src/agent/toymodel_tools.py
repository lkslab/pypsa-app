"""The playground's tools over the toy models in the knowledge base.

The toy models (`toymodels/` in the knowledge checkout) are small PyPSA
networks with a card, the code, the solved numbers and committed figure.json
charts. These tools are the playground skill's (`skills/playground/SKILL.md`):
once Bob has loaded it they let him read them and put their charts
in front of the user: `list_toy_models` and `open_toy_model` read the index
and a card, `read_toy_code` the model's code, `show_toy_figure` posts a
committed chart as a scriptless project figure bundle (the same back channel
an analyst's hand-written chart takes), `run_toy_script` runs a script that
re-solves a toy with changed knobs through the figure-script runner (a
regenerable bundle). A chart that carries a point is filed in Findings
through the report tools (the `core` toolset in `agent.tools`).

The index is also rendered as instruction text (`toy_index_text`) so the
agent picks a model without a tool call.
"""

import json
from typing import Any

import httpx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.context import TREE
from agent.deps import TurnDeps, back_channel_error, json_dict
from agent.deps import headers as _headers
from agent.figure_tools import create_figure_impl
from agent.knowledge_tools import _model_facing, knowledge_root
from agent.project_dir import exec_enabled as _exec_enabled
from agent_contract import knowledge
from agent_contract.knowledge import KnowledgeError

# The card keys `open_toy_model` returns, in reading order: the teaching
# material first, then the explanation, the reference material (sources,
# version) last.
_CARD_ORDER = (
    "id",
    "title",
    "summary",
    "teach",
    "concepts",
    "answers",
    "builds_on",
    "setup",
    "method",
    "knobs",
    "figures",
    "pypsa_example",
    "numbers",
    "limitations",
    "sources",
    "pypsa",
)

toy_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


def toy_index_text(deps: TurnDeps) -> str:
    """The toy index as an instruction block: the directory the scripts
    import from, then one line per model (id, title, concepts).

    Empty when the turn has no knowledge config or the models are not
    installed, so a prompt never breaks on a missing shelf.
    """
    if deps.knowledge is None:
        return ""
    root = knowledge_root(deps)
    try:
        toymodels = knowledge.toymodels_dir(root)
        rows = knowledge.toymodel_index(root)
    except KnowledgeError:
        return ""
    lines = [TREE.render("toy-index-heading", directory=str(toymodels))]
    for row in rows:
        concepts = ", ".join(str(c) for c in row.get("concepts") or [])
        title = row.get("title", "")
        lines.append(f"- {row['id']}: {title}" + (f" [{concepts}]" if concepts else ""))
    return "\n".join(lines) + "\n"


async def list_toy_models_impl(
    deps: TurnDeps, concept: str | None = None
) -> list[dict[str, Any]]:
    """Index rows, trimmed to what picks a model, optionally by concept tag."""
    with _model_facing():
        rows = knowledge.toymodel_index(knowledge_root(deps))
    wanted = concept.strip().lower() if concept else None
    out = []
    for row in rows:
        concepts = [str(c) for c in row.get("concepts") or []]
        if wanted and wanted not in (c.lower() for c in concepts):
            continue
        out.append(
            {
                "id": row["id"],
                "title": row.get("title", ""),
                "summary": row.get("summary", ""),
                "concepts": concepts,
                "answers": row.get("answers") or [],
                "figures": row.get("figures") or [],
                "numbers": row.get("numbers") or [],
                "builds_on": row.get("builds_on") or [],
                **(
                    {"pypsa_example": row["pypsa_example"]}
                    if row.get("pypsa_example")
                    else {}
                ),
            }
        )
    if wanted and not out:
        msg = (
            f"No toy model is tagged '{concept}'; "
            "call list_toy_models without a concept"
        )
        raise ModelRetry(msg)
    return out


async def open_toy_model_impl(deps: TurnDeps, slug: str) -> dict[str, Any]:
    """The card in reading order, with the solved values merged into `numbers`."""
    root = knowledge_root(deps)
    with _model_facing():
        card = knowledge.load_toymodel(root, slug)
        results = knowledge.toymodel_results(root, slug)
    values = results.get("numbers") if isinstance(results, dict) else None
    out: dict[str, Any] = {}
    for key in _CARD_ORDER:
        if key not in card:
            continue
        value = card[key]
        if key == "numbers" and isinstance(values, dict) and isinstance(value, list):
            value = [
                {**entry, "value": values.get(entry.get("id"))}
                if isinstance(entry, dict)
                else entry
                for entry in value
            ]
        out[key] = value
    for key, value in card.items():
        out.setdefault(key, value)
    meta = results.get("meta") if isinstance(results, dict) else None
    if isinstance(meta, dict):
        out["run"] = {k: meta.get(k) for k in ("pypsa", "solver", "runtime_s")}
    return out


async def read_toy_code_impl(deps: TurnDeps, slug: str) -> str:
    """The model's `model.py`, verbatim."""
    with _model_facing():
        return knowledge.toymodel_code(knowledge_root(deps), slug)


async def show_toy_figure_impl(
    deps: TurnDeps,
    slug: str,
    figure_id: str,
    title: str | None = None,
    caption: str = "",
) -> dict[str, Any]:
    """Post a committed toy chart as a scriptless project figure bundle."""
    root = knowledge_root(deps)
    with _model_facing():
        data = knowledge.toymodel_figure(root, slug, figure_id)
        card = knowledge.load_toymodel(root, slug)
    figure_title = title
    if not figure_title:
        for entry in card.get("figures") or []:
            if isinstance(entry, dict) and entry.get("id") == figure_id:
                figure_title = str(entry.get("title") or figure_id)
                break
    meta = {
        "title": figure_title or figure_id,
        "subtitle": str(card.get("title") or slug),
        "caption": caption,
        "source": f"toy model {slug}",
        "networks": [],
    }
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/project-figures",
            headers=_headers(deps),
            data={"script": "", "meta": json.dumps(meta)},
            files={"file": ("figure.json", data)},
        )
    except httpx.HTTPError as e:
        msg = f"Could not show the figure: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(back_channel_error(response))
    return json_dict(response)


async def run_toy_script_impl(
    deps: TurnDeps,
    script: str,
    title: str,
    subtitle: str = "",
    caption: str = "",
) -> dict[str, Any]:
    """Run a toy script through the figure-script runner as a regenerable bundle."""
    return await create_figure_impl(
        deps, script, title, subtitle, caption, source="toy model rerun", networks=[]
    )


async def _knowledge_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the reading tools without a knowledge config or once a halt fired."""
    deps = ctx.deps
    return tool_def if deps.knowledge is not None and deps.halt is None else None


async def _project_and_knowledge(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Showing a chart needs a project to file the bundle in, no exec config."""
    deps = ctx.deps
    active = (
        deps.knowledge is not None and deps.project is not None and deps.halt is None
    )
    return tool_def if active else None


@toy_toolset.tool(prepare=_knowledge_present)
async def list_toy_models(
    ctx: RunContext[TurnDeps], concept: str | None = None
) -> list[dict[str, Any]]:
    """List the toy models: id, title, summary, concept tags, the questions
    each answers, its figures (id and what each shows), its number ids and,
    where it has one, the toy model that shows it in a PyPSA optimisation.

    `concept` narrows the list to models tagged with it (a tag from the
    index in your instructions, e.g. "merit-order"); omit it for all.
    """
    return await list_toy_models_impl(ctx.deps, concept)


@toy_toolset.tool(prepare=_knowledge_present, retries=1)
async def open_toy_model(ctx: RunContext[TurnDeps], slug: str) -> dict[str, Any]:
    """Open one toy model's card, your preparation for explaining it: per
    concept the gap, the remedy, the figure that shows it and an example
    (`teach`, where the card has it), what the model sets up, every
    assumption with its value, how the optimisation is posed, the knobs a
    user can turn, its figures (id, title, what to look at), the toy model
    that shows the concept in an actual PyPSA optimisation
    (`pypsa_example`), its headline numbers with their solved values and
    units, its limitations and sources. Far more than one reply should
    carry: take what the conversation needs.
    """
    return await open_toy_model_impl(ctx.deps, slug)


@toy_toolset.tool(prepare=_knowledge_present, retries=1)
async def read_toy_code(ctx: RunContext[TurnDeps], slug: str) -> str:
    """The toy model's `model.py`: `build(**knobs)`, `solve`, `numbers`,
    `figures`. Quote the function that produces the effect you explain, cut
    to the lines that matter, and read `build`'s signature before writing a
    `run_toy_script` variant.
    """
    return await read_toy_code_impl(ctx.deps, slug)


@toy_toolset.tool(prepare=_project_and_knowledge, retries=1)
async def show_toy_figure(
    ctx: RunContext[TurnDeps],
    slug: str,
    figure_id: str,
    title: str | None = None,
    caption: str = "",
) -> dict[str, Any]:
    """Show one of a toy model's committed charts in the chat.

    `figure_id` is one of the ids the card lists. The chart appears in the
    reply where this call falls, after the text you wrote before it: say
    what to look at first. Returns the figure's id; file it in Findings with
    `edit_report` when it carries the point.
    """
    return await show_toy_figure_impl(ctx.deps, slug, figure_id, title, caption)


@toy_toolset.tool(prepare=_exec_enabled, retries=1)
async def run_toy_script(
    ctx: RunContext[TurnDeps],
    script: str,
    title: str,
    subtitle: str = "",
    caption: str = "",
) -> dict[str, Any]:
    """Re-solve a toy model with changed knobs, or draw a chart of your own
    from one, by running a Python script that writes a figure.json to
    sys.argv[1] (see the toy guide in your instructions).

    The chart is stored with its script, so the user can regenerate it and
    you can `regenerate_figure` it. A failing script or a rejected chart
    gets one retry round with the findings. Returns the figure's id; file
    it in Findings with `edit_report` when it carries the point.
    """
    return await run_toy_script_impl(ctx.deps, script, title, subtitle, caption)
