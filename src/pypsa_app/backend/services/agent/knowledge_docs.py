"""What a session's agent read beyond its files, served to an observer.

The Context tab lists the knowledge base cards, policy registry queries and
instruction text a session consumed. None of those is a file in the project:
the cards are loaded by the retrieval tools from the knowledge checkout, the
registry answers come out of CSV tables, and the instructions are string
constants sent as the system prompt, and the tool definitions the model is
handed at turn start are built by the toolsets' hooks. The subagents a turn
can dispatch have instructions and tools of their own, listed under
`subagents/<name>/`. Each is addressed here by a document path that mirrors
the tool call which produced it, and rendered as YAML text so the reader
sees the card the tool loaded rather than a paraphrase.

Read-only and observer-safe: nothing here fetches the knowledge base, so an
observer never triggers a clone; a checkout that is not there yet reads as
"not found". The third sanctioned backend→agent import, next to the referee's
citation loaders and the local-mode transport (see CLAUDE.md).
"""

import logging
from pathlib import Path
from typing import Any, Literal, cast, get_args

import httpx
import yaml
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agent import knowledge
from agent.bob import INSTRUCTIONS as BOB_INSTRUCTIONS
from agent.bob import landing_text
from agent.deps import TurnDeps
from agent.interview import CHAT, CONSULTANT, project_instructions_text, study_text
from agent.inventory import ToolSpec, subagent_tools, visible_tools
from agent.knowledge import CarrierBook, Model
from agent.nested_agents import SUBAGENTS, SubagentSpec
from agent.playground import INSTRUCTIONS as PLAYGROUND_INSTRUCTIONS
from agent.registry import (
    TABLES,
    RegistryError,
    Table,
    coverage,
    query,
    registry_dir,
)
from agent.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo
from agent.skills import PLAYGROUND_SKILL, STUDY_SKILL
from agent.study_types import study_type_text
from agent.toymodel_tools import toy_index_text
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import AgentSession
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.services.agent.landing import landing_state
from pypsa_app.backend.services.projects.workdir import (
    WorkflowNotReadyError,
    project_dir,
)
from pypsa_app.backend.services.projects.workflow import (
    default_workflow_url,
    workflow_status,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

INSTRUCTIONS_PATH = "instructions"
POLICY_PREFIX = "policy"
TOOLS_PREFIX = "tools"
SUBAGENTS_PREFIX = "subagents"
# Where the subagent registry lives, for the index document.
SUBAGENTS_SOURCE = "src/agent/nested_agents.py"
# Where the tool definitions are assembled from, for the reader who wants to
# see the code behind a description.
TOOLS_SOURCE = "src/agent/tools.py"
# Where the instruction text lives in this repo, for the reader who wants to
# see or change the words themselves.
INSTRUCTIONS_SOURCE = "src/agent/interview.py"
# Where the main agent's instructions live, the text of a turn outside the study.
BOB_SOURCE = "src/agent/bob.py"
# Where the playground agent's instructions live.
PLAYGROUND_SOURCE = "src/agent/playground.py"

Kind = Literal["instructions", "knowledge", "policy", "tools"]

_MODELS: frozenset[str] = frozenset(get_args(Model))
_BOOKS: frozenset[str] = frozenset(get_args(CarrierBook))
# "recipes" is the carriers shelf's pre-rename name; sessions stored before
# the rename replay their tool calls as that path.
_CARRIER_SHELVES: frozenset[str] = frozenset({"carriers", "recipes"})
_TABLES: frozenset[str] = frozenset(TABLES)
# The playground's shelf: the index, a model's card (with its results) or
# its code.
TOYMODELS_SHELF = "toymodels"


class KnowledgeDocument(BaseModel):
    """One document of a session's context, as text.

    `source` is the file the content came from, relative to its repository:
    this app's for the instructions, the knowledge base's for a card or a
    registry table.
    """

    path: str
    kind: Kind
    title: str
    content: str
    source: str


class KnowledgeDocumentError(DomainError):
    """The document path names nothing the session could have read."""

    status_code = 404

    def __init__(self, detail: str = "Unknown document") -> None:
        super().__init__(detail)


class PolicyFilters(BaseModel):
    """The filters a `query_policy` call narrowed its table with."""

    year: int | None = None
    technology: str | None = None
    scenario: str | None = None


class SubagentSummary(BaseModel):
    """One subagent a turn can dispatch: its name, source and tools."""

    name: str
    source: str
    tools: list[ToolSpec]


async def session_document(
    db: Session | None,
    session: AgentSession,
    path: str,
    filters: PolicyFilters,
    *,
    stage: Stage = "scoping",
) -> KnowledgeDocument:
    """Resolve a document path for a session at its study's stage.

    `instructions` is the text the session's turns are prompted with;
    `tools` and `tools/<name>` the definitions the model is handed;
    `subagents`, `subagents/<name>/instructions` and
    `subagents/<name>/tools[/<tool>]` the same for a nested agent;
    `policy/<CC>/coverage` and `policy/<CC>/<table>` replay a registry call;
    every other path is a shelf into the knowledge base: `topics`,
    `topics/<slug>`, `carriers`, `carriers/<slug>`, `carriers/<book>/<slug>` (and
    `recipes/<book>/<slug>`, the pre-rename path stored sessions replay),
    `methods/<slug>`,
    `data-quality/<model>/<CC>`, and the playground's `toymodels`,
    `toymodels/<slug>` (the card with its results) and
    `toymodels/<slug>/model.py` (the code, verbatim).
    """
    parts = [p for p in path.strip("/").split("/") if p]
    if parts == [INSTRUCTIONS_PATH]:
        return KnowledgeDocument(
            path=INSTRUCTIONS_PATH,
            kind="instructions",
            title="Instructions",
            content=await instructions_text(db, session, stage),
            source=_instructions_source(session),
        )
    if parts and parts[0] == TOOLS_PREFIX:
        return _tools_document(await session_tools(db, session, stage), parts[1:])
    if parts and parts[0] == SUBAGENTS_PREFIX:
        return await _subagent_document(db, session, parts[1:])
    root = settings.knowledge_path
    if parts and parts[0] == POLICY_PREFIX:
        return _policy_document(root, parts[1:], filters)
    return _knowledge_document(root, parts)


def study_active(session: AgentSession) -> bool:
    """Whether the session's turns run the study consultant rather than Bob."""
    return session.active_skill == STUDY_SKILL


def playground_active(session: AgentSession) -> bool:
    """Whether the session's turns run the playground agent."""
    return session.active_skill == PLAYGROUND_SKILL


def _instructions_source(session: AgentSession) -> str:
    if study_active(session):
        return INSTRUCTIONS_SOURCE
    if playground_active(session):
        return PLAYGROUND_SOURCE
    return BOB_SOURCE


async def instructions_text(
    db: Session | None, session: AgentSession, stage: Stage = "scoping"
) -> str:
    """The instruction text a turn of this session is prompted with.

    Assembled the way the agents' instruction hooks do. In the playground it
    is the playground agent's text, the project sentence and the toy index;
    outside the study otherwise (no active skill, or a study that ended) it
    is Bob's: his text, the project sentence and the landing block (networks,
    specs, State); in the study it is the consultant identity, then the chat
    block for a session
    without a project or the project sentence and the interview method at
    the study's stage for one with a project. The tile the chat was opened
    from, when one was, and then the session's own instructions close both.
    """
    info = _project_info(db, session, stage)
    project_block = None
    if info is not None and session.project is not None:
        workflow = await workflow_status(session.project)
        project_block = project_instructions_text(
            Path(info.workdir), info.workflow_url, workflow.status, workflow.error
        )
    if playground_active(session):
        blocks = [PLAYGROUND_INSTRUCTIONS]
        if project_block is not None:
            blocks.append(project_block)
        blocks.append(_toy_index(session))
    elif not study_active(session):
        blocks = [BOB_INSTRUCTIONS]
        if info is not None and project_block is not None:
            blocks += [project_block, landing_text(info)]
    else:
        blocks = [CONSULTANT]
        if session.project is None:
            blocks.append(CHAT)
        else:
            if project_block is not None:
                blocks.append(project_block)
            blocks.append(study_text(stage))
    if tile := study_type_text(session.study_type):
        blocks.append(tile)
    if session.instructions:
        blocks.append(session.instructions)
    return "\n\n".join(block.strip("\n") for block in blocks) + "\n"


async def session_tools(
    db: Session | None, session: AgentSession, stage: Stage = "scoping"
) -> list[ToolSpec]:
    """The tools a turn of this session hands the model, as of this code.

    Built from deps the way a turn builds them: exec and project only with a
    materialized project, at the study's stage, knowledge whenever the app
    has a knowledge path. The client is never used, the hooks only read the
    deps.
    """
    async with httpx.AsyncClient() as http:
        return await visible_tools(_session_deps(db, session, http, stage))


async def session_subagents(
    db: Session | None, session: AgentSession
) -> list[SubagentSummary]:
    """The subagents a turn of this session can dispatch, with their tools."""
    async with httpx.AsyncClient() as http:
        deps = _session_deps(db, session, http)
        return [
            SubagentSummary(
                name=spec.name,
                source=spec.source,
                tools=await subagent_tools(spec, deps),
            )
            for spec in SUBAGENTS.values()
        ]


def _toy_index(session: AgentSession) -> str:
    """The toy index block the playground renders, off stand-in deps."""
    deps = TurnDeps(
        app_base_url="http://unused.invalid",
        turn_token="",
        http=httpx.AsyncClient(),
        knowledge=KnowledgeConfig(root=str(settings.knowledge_path)),
        active_skill=session.active_skill,
    )
    return toy_index_text(deps)


def _project_info(
    db: Session | None, session: AgentSession, stage: Stage
) -> ProjectDirInfo | None:
    """The `ProjectDirInfo` a turn of this session carries, built the way
    `turns._build_payload` builds it; None when the checkout is not there.

    Without a `db` (a session built in memory, as the observer tests do) the
    landing state is empty: no networks, no specs."""
    project = session.project
    if project is None:
        return None
    try:
        root = project_dir(project)
    except WorkflowNotReadyError:
        # No checkout yet, so a turn would not carry the block either.
        return None
    landing = landing_state(db, project, session.id) if db is not None else None
    return ProjectDirInfo(
        project_id=str(project.id),
        workflow_url=project.workflow_url,
        workdir=str(root),
        stage=stage,
        networks=landing.networks if landing else [],
        specs=landing.specs if landing else None,
    )


def _session_deps(
    db: Session | None,
    session: AgentSession,
    http: httpx.AsyncClient,
    stage: Stage = "scoping",
) -> TurnDeps:
    """Deps the way a turn builds them, for listing tools; never used to call."""
    project_info = _project_info(db, session, stage)
    exec_config: ExecConfig | None = None
    if settings.agent_exec_active:
        exec_config = ExecConfig(
            python=settings.agent_exec_python,
            timeout=settings.agent_exec_timeout,
            output_cap=settings.agent_exec_output_cap,
            default_repo_url=default_workflow_url(),
            dryrun_timeout=settings.agent_dryrun_timeout,
            report_run_timeout=settings.report_run_timeout,
        )
    return TurnDeps(
        app_base_url="http://unused.invalid",
        turn_token="",
        http=http,
        exec_config=exec_config,
        project=project_info,
        knowledge=KnowledgeConfig(root=str(settings.knowledge_path)),
        active_skill=session.active_skill,
        study_type=session.study_type,
    )


def _tools_document(
    tools: list[ToolSpec],
    rest: list[str],
    *,
    prefix: str = TOOLS_PREFIX,
    source: str = TOOLS_SOURCE,
) -> KnowledgeDocument:
    if not rest:
        rows = [{"name": t.name, "description": t.description} for t in tools]
        return KnowledgeDocument(
            path=prefix,
            kind="tools",
            title=f"{len(tools)} tools",
            content=_dump(rows),
            source=source,
        )
    if len(rest) != 1:
        raise KnowledgeDocumentError
    spec = next((t for t in tools if t.name == rest[0]), None)
    if spec is None:
        raise KnowledgeDocumentError
    return KnowledgeDocument(
        path=f"{prefix}/{spec.name}",
        kind="tools",
        title=spec.name,
        content=_dump(spec.model_dump()),
        source=source,
    )


async def _subagent_document(
    db: Session | None, session: AgentSession, rest: list[str]
) -> KnowledgeDocument:
    """The index, one subagent's instructions, or its tools index or one tool."""
    if not rest:
        summaries = await session_subagents(db, session)
        rows = [{"name": s.name, "tools": [t.name for t in s.tools]} for s in summaries]
        return KnowledgeDocument(
            path=SUBAGENTS_PREFIX,
            kind="tools",
            title=f"{len(rows)} subagents",
            content=_dump(rows),
            source=SUBAGENTS_SOURCE,
        )
    spec: SubagentSpec | None = SUBAGENTS.get(rest[0])
    if spec is None or len(rest) < 2:  # noqa: PLR2004 name plus instructions or tools
        raise KnowledgeDocumentError
    name, shelf, tail = rest[0], rest[1], rest[2:]
    if shelf == INSTRUCTIONS_PATH and not tail:
        return KnowledgeDocument(
            path=f"{SUBAGENTS_PREFIX}/{name}/{INSTRUCTIONS_PATH}",
            kind="instructions",
            title=f"{name} instructions",
            content=spec.instructions.strip("\n") + "\n",
            source=spec.source,
        )
    if shelf == TOOLS_PREFIX:
        async with httpx.AsyncClient() as http:
            tools = await subagent_tools(spec, _session_deps(db, session, http))
        return _tools_document(
            tools,
            tail,
            prefix=f"{SUBAGENTS_PREFIX}/{name}/{TOOLS_PREFIX}",
            source=spec.source,
        )
    raise KnowledgeDocumentError


def _knowledge_document(root: Path, parts: list[str]) -> KnowledgeDocument:
    if not parts:
        raise KnowledgeDocumentError
    shelf, rest = parts[0], parts[1:]
    if shelf == TOYMODELS_SHELF and len(rest) == 2 and rest[1] == "model.py":  # noqa: PLR2004 slug plus the code file
        # The one document that is code, not a card: served verbatim.
        try:
            code = knowledge.toymodel_code(root, rest[0])
            card, _ = knowledge.locate_toymodel(root, rest[0])
        except knowledge.KnowledgeError as exc:
            raise KnowledgeDocumentError(str(exc)) from exc
        return KnowledgeDocument(
            path="/".join(parts),
            kind="knowledge",
            title=f"{card.get('title') or rest[0]} (code)",
            content=code,
            source=f"toymodels/{rest[0]}/model.py",
        )
    try:
        doc, title, source = _load_card(root, shelf, rest)
    except knowledge.KnowledgeError as exc:
        raise KnowledgeDocumentError(str(exc)) from exc
    return KnowledgeDocument(
        path="/".join(parts),
        kind="knowledge",
        title=title,
        content=_dump(doc),
        source=_relative(root, source),
    )


def _load_card(  # noqa: PLR0911 one return per shelf shape
    root: Path, shelf: str, rest: list[str]
) -> tuple[Any, str, Path]:
    """The parsed card, a title for it and the file it came from; a miss raises."""
    if shelf == "topics" and not rest:
        return knowledge.topic_index(root), "Topics", knowledge.topics_dir(root)
    if shelf == "topics" and len(rest) == 1:
        doc, path = knowledge.locate_topic(root, rest[0])
        return doc, str(doc.get("title") or rest[0]), path
    if shelf == "carriers" and not rest:
        return knowledge.carrier_index(root), "Carriers", knowledge.carriers_dir(root)
    if shelf in _CARRIER_SHELVES and 1 <= len(rest) <= 2:  # noqa: PLR2004 slug, or book plus slug
        # A card is addressed by slug alone or under its book; the book only narrows.
        book = rest[0] if len(rest) == 2 else None  # noqa: PLR2004
        if book is not None and book not in _BOOKS:
            raise KnowledgeDocumentError
        doc, path = knowledge.locate_carrier(
            root, rest[-1], cast("CarrierBook", book) if book else None
        )
        return doc, str(doc.get("title") or rest[-1]), path
    if shelf == "methods" and len(rest) == 1:
        doc, path = knowledge.locate_method(root, rest[0])
        return doc, str(doc.get("title") or rest[0]), path
    if shelf == TOYMODELS_SHELF and not rest:
        return (
            knowledge.toymodel_index(root),
            "Toy models",
            knowledge.toymodels_dir(root) / "index.yaml",
        )
    if shelf == TOYMODELS_SHELF and len(rest) == 1:
        doc, path = knowledge.locate_toymodel(root, rest[0])
        results = knowledge.toymodel_results(root, rest[0])
        if results:
            doc = {**doc, "results": results}
        return doc, str(doc.get("title") or rest[0]), path
    if shelf == "data-quality" and len(rest) == 2 and rest[0] in _MODELS:  # noqa: PLR2004 model plus country
        model = cast("Model", rest[0])
        doc, path = knowledge.locate_country(root, model, rest[1])
        return doc, f"Data quality for {rest[1].upper()} ({model})", path
    raise KnowledgeDocumentError


def _policy_document(
    root: Path, parts: list[str], filters: PolicyFilters
) -> KnowledgeDocument:
    if len(parts) != 2:  # noqa: PLR2004 country plus table or coverage
        raise KnowledgeDocumentError
    country, table = parts[0].upper(), parts[1]
    path = f"{POLICY_PREFIX}/{country}/{table}"
    try:
        if table == "coverage":
            doc: Any = dict(coverage(root, country))
            return KnowledgeDocument(
                path=path,
                kind="policy",
                title=f"Policy coverage for {country}",
                content=_dump(doc),
                source=_relative(root, registry_dir(root) / "coverage.csv"),
            )
        if table not in _TABLES:
            raise KnowledgeDocumentError
        rows = query(
            root,
            country,
            cast("Table", table),
            year=filters.year,
            technology=filters.technology,
            scenario=filters.scenario,
        )
    except RegistryError as exc:
        raise KnowledgeDocumentError(str(exc)) from exc
    applied = {k: v for k, v in filters.model_dump().items() if v is not None}
    doc = {"country": country, "table": table, "filters": applied, "rows": rows}
    return KnowledgeDocument(
        path=path,
        kind="policy",
        title=f"{table.capitalize()} for {country}",
        content=_dump(doc),
        source=_relative(root, registry_dir(root) / f"{table}.csv"),
    )


def _relative(root: Path, path: Path) -> str:
    """A knowledge file as the knowledge repository names it."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _dump(doc: Any) -> str:
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=88)
