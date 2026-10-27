"""The playground's tools over the toy models in the knowledge base.

The toy models (`toymodels/` in the knowledge checkout) are small PyPSA
networks with a card, the code and the solved numbers. These tools are the
playground skill's (`skills/playground/SKILL.md`): once Bob has loaded it
they let him read them: `list_toy_models` and `open_toy_model` read the
index and a card, `read_toy_code` the model's code. A number that carries a
point is offered for the Project report, written through the report tools
(the `core` toolset in `agent.tools`) on the user's yes.

The index is also rendered as instruction text (`toy_index_text`) so the
agent picks a model without a tool call.
"""

from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent_contract import knowledge
from agent_contract.knowledge import KnowledgeError
from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps, tools_open
from pypsa_app.backend.agent.knowledge_tools import _model_facing, knowledge_root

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


async def _knowledge_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the reading tools without a knowledge config or once the turn's
    tools closed (a halt, or a question card on screen)."""
    deps = ctx.deps
    return tool_def if deps.knowledge is not None and tools_open(deps) else None


async def _project_and_knowledge(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Showing a chart needs a project to file the bundle in, no exec config."""
    deps = ctx.deps
    active = (
        deps.knowledge is not None and deps.project is not None and tools_open(deps)
    )
    return tool_def if active else None


@effects.tool(toy_toolset, touches=frozenset(), prepare=_knowledge_present)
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


@effects.tool(toy_toolset, touches=frozenset(), prepare=_knowledge_present, retries=1)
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


@effects.tool(toy_toolset, touches=frozenset(), prepare=_knowledge_present, retries=1)
async def read_toy_code(ctx: RunContext[TurnDeps], slug: str) -> str:
    """The toy model's `model.py`: `build(**knobs)`, `solve`, `numbers`,
    `figures`. Quote the function that produces the effect you explain, cut
    to the lines that matter.
    """
    return await read_toy_code_impl(ctx.deps, slug)
