"""Shared turn helpers for the agent tool and route tests."""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, overload

import pytest
from pydantic_ai import RunContext
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage
from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.agent import model as model_module
from pypsa_app.backend.agent import primary
from pypsa_app.backend.agent.deps import Exec, TurnDeps
from pypsa_app.backend.agent.loop import turn_deps, turn_events
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
    Project,
    ProjectMember,
    ProjectRole,
)
from pypsa_app.backend.schemas.agent import ToolCallPart
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import ModelConfig, MonitorContext, ProjectDirInfo
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.resume import monitor_context
from pypsa_app.backend.services.agent.session_log import (
    ZERO_ID,
    LogFrame,
    SessionLog,
)
from pypsa_app.backend.services.agent.turn_input import (
    TurnInput,
    TurnView,
    build_turn_input,
)
from pypsa_app.backend.services.agent.turn_open import (
    open_interactive_turn,
    open_regenerate_turn,
)
from pypsa_app.backend.services.agent.turn_sink import NewPart, TurnSignal
from pypsa_app.backend.services.agent.versions import prompt_text
from pypsa_app.backend.services.networks.scan import ready_networks
from pypsa_app.backend.workdir.paths import create_session_dir
from pypsa_app.worker.tick import REAL_PHASES, _evaluate_phase
from runner.calls.executor import Executor, LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from tests.support.agent_llm import patch_build_model
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from pydantic_ai.models import Model
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from runner.envstore import EnvSurface


# The connection a helper-built `TurnDeps` and `TurnInput` carry, never dialled.
PROBE_MODEL = ModelConfig(model="test", base_url="http://llm")


def make_turn(**fields: Any) -> TurnInput:
    """A `TurnInput` over made-up ids and a chat role, ``fields`` overriding any."""
    project_id = fields.pop("project_id", uuid.uuid4())
    defaults: dict[str, Any] = {
        "session_id": uuid.uuid4(),
        "message_id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "project_id": project_id,
        "prompt": "hi",
        "history": [],
        "skills": (),
        "monitors": MonitorContext(),
        "model": PROBE_MODEL,
        "exec": None,
        "project": ProjectDirInfo(project_id=str(project_id), workdir=""),
        "knowledge": None,
        "policy": None,
        "backends": [],
        "local_mode": False,
        "timeout": 300.0,
        "title": None,
        "parts": (),
        "view": TurnView(),
    }
    merged = defaults | fields
    merged["skills"] = tuple(merged["skills"])
    merged["parts"] = tuple(merged["parts"])
    return TurnInput(**merged)


async def collect_events(
    turn: TurnInput,
    *,
    executor: Executor | None = None,
    envs: EnvSurface | None = None,
) -> list[TurnSignal]:
    """Every wire event and signal the turn yields, run over a local executor."""
    deps = turn_deps(
        turn,
        CallSurface(
            executor or LocalExecutor("pixi", WorkdirLocks()), envs or DisabledEnvs()
        ),
    )
    return [event async for event in turn_events(turn, deps)]


async def session_frames(log: SessionLog, session_id: uuid.UUID) -> list[LogFrame]:
    """Every frame the session's log holds, in log order."""
    return await log.read_after(session_id, ZERO_ID)


def of[T](events: Sequence[object], kind: type[T]) -> list[T]:
    """The events of one class, in order."""
    return [e for e in events if isinstance(e, kind)]


def tool_calls(events: Sequence[object]) -> list[ToolCallPart]:
    """The tool-call parts the events add, in order."""
    return [e.part for e in of(events, NewPart) if isinstance(e.part, ToolCallPart)]


EXEC_CONFIG = ExecConfig(
    python="python3",
    timeout=30,
    output_cap=4096,
    default_repo_url="http://repo",
    dryrun_timeout=300,
)


# the tools that need code execution, `delegate` included
EXEC_TOOLS = {
    "run_python",
    "run_shell",
    "read_file",
    "fetch_files",
    "write_file",
    "edit_file",
    "dry_run",
    "delegate",
}


def exec_turn(**fields: Any) -> TurnInput:
    """A `make_turn` with code execution on, pre-bundle, over a missing workdir."""
    project_id = fields.setdefault("project_id", uuid.uuid4())
    defaults: dict[str, Any] = {
        "prompt": "run the workflow",
        "exec": EXEC_CONFIG,
        "project": ProjectDirInfo(
            project_id=str(project_id),
            workflow_url="http://repo",
            workdir=f"/nonexistent/projects/{project_id}",
            stage="pre-bundle",
        ),
    }
    return make_turn(**(defaults | fields))


def local_exec(
    config: ExecConfig = EXEC_CONFIG,
    *,
    executor: Executor | None = None,
    envs: EnvSurface | None = None,
) -> Exec:
    """An `Exec` over a local executor and disabled envs unless given."""
    return Exec(
        config=config,
        executor=executor or LocalExecutor("pixi", WorkdirLocks()),
        envs=envs or DisabledEnvs(),
    )


def bare_deps(**fields: Any) -> TurnDeps:
    """`TurnDeps` over made-up ids, for a tool or prompt that reaches no service."""
    project_id = fields.pop("project_id", uuid.uuid4())
    fields.setdefault("project", ProjectDirInfo(project_id=str(project_id), workdir=""))
    fields.setdefault("model", PROBE_MODEL)
    return TurnDeps(
        user_id=uuid.uuid4(),
        project_id=project_id,
        session_id=uuid.uuid4(),
        message_id=uuid.uuid4(),
        **fields,
    )


def deps_for(
    db: Session,
    *,
    user: User | None = None,
    project_row: Project | None = None,
    session: AgentSession | None = None,
    **fields: Any,
) -> TurnDeps:
    """`TurnDeps` over committed rows: the user (a fresh one unless given), a project
    they own and a session of theirs. ``fields`` set the deps' own fields."""
    user = user or add_user(db)
    project_row = project_row or add_project(db, user)
    session = session or add_session(db, user, project_row)
    fields.setdefault(
        "project", ProjectDirInfo(project_id=str(project_row.id), workdir="")
    )
    fields.setdefault("model", PROBE_MODEL)
    return TurnDeps(
        user_id=user.id,
        project_id=project_row.id,
        session_id=session.id,
        message_id=uuid.uuid4(),
        **fields,
    )


# A bare identifier or a call on one, so file names, anchors and markdown never match.
_TOOL_MENTION_RE = re.compile(r"`([a-z_][a-z0-9_]*)(?:\([^`]*\))?`")


def backticked_tool_mentions(text: str) -> set[str]:
    """The backticked identifiers in ``text`` that could name a tool."""
    return set(_TOOL_MENTION_RE.findall(text))


def _through_the_seam(deps: TurnDeps, model: Model) -> Model:
    """``model`` as `build_model(deps.model)` returns it, so a helper hands
    `agent.run` the model the one seam builds."""
    with pytest.MonkeyPatch.context() as mp:
        patch_build_model(mp, model)
        return model_module.build_model(deps.model)


async def _seen_tools(deps: TurnDeps) -> list[Any]:
    """The function and output tools the model was offered on a one-request text turn.

    `TestModel` cannot answer in text once the agent has an output tool, so a
    scripted `FunctionModel` stands in.
    """
    seen: list[Any] = []

    def reply(messages: list[Any], info: AgentInfo) -> ModelResponse:
        seen.extend([*info.function_tools, *info.output_tools])
        return ModelResponse(parts=[TextPart("ok")])

    built = _through_the_seam(deps, FunctionModel(reply))
    await primary.agent.run("hi", deps=deps, model=built)
    return seen


async def tool_names(deps: TurnDeps) -> set[str]:
    """The names of the tools the model saw for this turn's dependencies."""
    return {t.name for t in await _seen_tools(deps)}


async def tool_description(deps: TurnDeps, name: str) -> str:
    """The description the model saw for tool `name` on this turn."""
    (tool,) = [t for t in await _seen_tools(deps) if t.name == name]
    return tool.description or ""


async def instructions_text(deps: TurnDeps) -> str:
    """The system message the model saw for this turn's dependencies."""
    seen: list[str] = []

    def capture(messages: list[Any], info: AgentInfo) -> ModelResponse:
        request = messages[-1]
        assert isinstance(request, ModelRequest)
        seen.append(request.instructions or "")
        return ModelResponse(parts=[TextPart("ok")])

    built = _through_the_seam(deps, FunctionModel(capture))
    await primary.agent.run("hi", deps=deps, model=built)
    return seen[-1]


def run_context(deps: TurnDeps) -> RunContext[TurnDeps]:
    """The one factory for a `RunContext` to await a tool or instruction through."""
    model = _through_the_seam(deps, TestModel())
    return RunContext(deps=deps, model=model, usage=RunUsage())


def mint_turn(db: Session, user: User, project: Project) -> AgentSession:
    """A session in ``project`` with one turn.

    Creates the session's dir eagerly, mirroring what the create-session route
    does, so callers see the same guarantee a real session carries.
    """
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    create_session_dir(project, session.id)
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return session


def queue_turn(
    db: Session,
    session: AgentSession,
    prompt: str = "hi",
    status: MessageStatus = MessageStatus.QUEUED,
) -> AgentMessage:
    """A prompt row and an assistant reply at ``status`` in ``session``, committed.

    A queued reply is open, so pass a settled ``status`` to stack several.
    """
    prompt_row = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": prompt}]},
    )
    db.add(prompt_row)
    db.flush()
    reply = AgentMessage(
        session_id=session.id,
        prompt_id=prompt_row.id,
        role="assistant",
        parts={},
        status=status,
    )
    db.add(reply)
    db.commit()
    return reply


def enqueue_turn(
    db: Session, session: AgentSession, prompt: str = "hi"
) -> AgentMessage:
    """`queue_turn`, plus the open `turn` job a worker claims it through."""
    reply = queue_turn(db, session, prompt)
    jobs.enqueue(db, "turn", reply.id, group_key=f"session:{session.id}")
    db.commit()
    return reply


def turn_input_for(
    db: Session, session: AgentSession, *, skills: list[str] | None = None
) -> TurnInput:
    """The input of a fresh turn in ``session``, whose skills ``skills`` sets.

    The turn's reply is settled ERROR, so a test can build several in one session.
    """
    if skills is not None:
        session.skills = skills
        db.commit()
    message = queue_turn(db, session, status=MessageStatus.ERROR)
    return build_turn_input(db, message, networks_payload(db, session.project))


def networks_payload(db: Session, project: Project) -> list[dict[str, str]]:
    """The ready networks as the turn start lists them."""
    return [{"path": e.path, "name": e.name} for e in ready_networks(db, project)]


def seed_turn(
    db: Session,
    *,
    user: User | None = None,
    project: Project | None = None,
    workflow_url: str | None = None,
    model_id: str | None = None,
    prompt: str = "hi",
    **session_fields: Any,
) -> AgentMessage:
    """A queued turn in a fresh session: the user, the project (the user owns
    it) and the session are created unless given. ``session_fields`` set the
    session's own columns (``model``, ``skills``)."""
    user = user or add_user(db)
    if project is None:
        project = Project(name="p", workflow_url=workflow_url, model_id=model_id)
        project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
        db.add(project)
        db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id, **session_fields)
    db.add(session)
    db.flush()
    return queue_turn(db, session, prompt)


def seed_first_exchange_session(
    db: Session,
    user_text: str = "What is the peak load?",
    *,
    project_name_is_default: bool = False,
) -> tuple[User, AgentSession, AgentMessage]:
    """A session shaped exactly like a fresh first exchange: one user message
    then a streaming assistant message, still under its app-set default name."""
    user = add_user(db)
    project = Project(name="p", name_is_default=project_name_is_default)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(
        user_id=user.id, name=DEFAULT_SESSION_NAME, project_id=project.id
    )
    db.add(session)
    db.flush()
    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": user_text}]},
        )
    )
    reply = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(reply)
    db.commit()
    return user, session, reply


@dataclass(frozen=True)
class OpenedTurn:
    """What an opened turn's hand-over carried: the fields tests read, cheap to
    build with no model configured."""

    session_id: uuid.UUID
    message_id: uuid.UUID
    prompt: str
    history: list[dict[str, Any]]
    skills: tuple[str, ...]
    monitors: dict[str, Any]


def opened_turn(db: Session, message_id: uuid.UUID) -> OpenedTurn:
    """The hand-over fields of the committed turn ``message_id``, claiming the
    monitors it carries as the real input build does, and committing them."""
    message = db.get(AgentMessage, message_id)
    assert message is not None
    session = message.session
    assert message.prompt_id is not None
    prompt_row = db.get(AgentMessage, message.prompt_id)
    opened = OpenedTurn(
        session_id=session.id,
        message_id=message_id,
        prompt=prompt_text(prompt_row),
        history=build_history(session),
        skills=tuple(session.skills),
        monitors=monitor_context(db, session, delivered_message_id=message.prompt_id),
    )
    db.commit()
    return opened


def open_interactive(
    db: Session,
    session: AgentSession,
    content: str,
) -> OpenedTurn:
    """`open_interactive_turn`, then the opened turn's hand-over fields."""
    message_id = uuid.uuid4()
    open_interactive_turn(db, session, content, message_id)
    return opened_turn(db, message_id)


def open_regenerate(
    db: Session, session: AgentSession, target_id: uuid.UUID
) -> OpenedTurn:
    """`open_regenerate_turn`, then the opened turn's hand-over fields."""
    message_id = uuid.uuid4()
    open_regenerate_turn(db, session, target_id, message_id)
    return opened_turn(db, message_id)


class OpenedTurns(Sequence[OpenedTurn]):
    """The turns opened so far, read off the `turn` jobs in the order they queued.

    Each entry is built from the committed rows on first access and kept.
    """

    def __init__(self) -> None:
        self._seen: dict[uuid.UUID, OpenedTurn] = {}

    def _all(self) -> list[OpenedTurn]:
        with new_session() as db:
            ids = db.scalars(
                select(Job.ref_id).where(Job.kind == "turn").order_by(Job.created_at)
            ).all()
            for message_id in ids:
                if message_id not in self._seen:
                    self._seen[message_id] = opened_turn(db, message_id)
            return [self._seen[message_id] for message_id in ids]

    def __len__(self) -> int:
        return len(self._all())

    @overload
    def __getitem__(self, index: int) -> OpenedTurn: ...
    @overload
    def __getitem__(self, index: slice) -> list[OpenedTurn]: ...
    def __getitem__(self, index: int | slice) -> OpenedTurn | list[OpenedTurn]:
        return self._all()[index]

    def __eq__(self, other: object) -> bool:
        return isinstance(other, list) and self._all() == other

    __hash__ = None  # type: ignore[assignment]


def capture_opened_turns(monkeypatch: pytest.MonkeyPatch) -> OpenedTurns:
    """The turns opened from here on, to read their hand-over fields. No turn runs."""
    return OpenedTurns()


STUDY_HEADINGS = ("## Scoping", "## Pre-bundle", "## Post-oracle")


def study_sections(body: str) -> dict[str, str]:
    """Split the study body on its `## ` headings; "" holds the preamble."""
    sections: dict[str, list[str]] = {"": []}
    current = ""
    for line in body.split("\n"):
        if line.startswith("## "):
            current = line
            sections[current] = []
        else:
            sections[current].append(line)
    return {k: "\n".join(v) for k, v in sections.items()}


async def evaluate_monitors(log: SessionLog) -> None:
    """One tick's evaluate phase (monitor transitions, then the session announces);
    a failure raises instead of being folded into the tick's health."""
    exc = await _evaluate_phase(REAL_PHASES, log)
    if exc is not None:
        raise exc
