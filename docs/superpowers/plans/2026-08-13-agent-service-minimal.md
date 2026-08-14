# Agent Service Minimal Version Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An AI assistant chat at `/assistant` backed by a new sibling `agent` service running a PydanticAI loop, with tools `list_networks` and `save_report`, so a user can chat and get a markdown report saved as a regular app report.

**Architecture:** pypsa-app keeps chat UI, auth, persistence, and browser SSE. A new `src/agent/` FastAPI service (same Docker image, second command) runs the LLM tool loop for all sessions and streams typed SSE events back per turn. Agent tools call back into pypsa-app over REST with a short-lived signed turn token. Design spec: `docs/superpowers/specs/2026-08-13-agent-service-design.md`.

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Alembic, itsdangerous, httpx, PydanticAI (`pydantic-ai-slim[anthropic,openai]`), React 19, TanStack Query, openapi-fetch, vitest, pytest.

## Global Constraints

- Python >= 3.13. Relative imports are banned (ruff `ban-relative-imports = "all"`).
- Ruff enforces type annotations (ANN) and no print (T20). Run `uv run ruff check src/ tests/` after each Python task.
- Comments and docstrings: short and precise. Never join clauses with a dash, semicolon, or colon.
- Conventional commits (`feat:`, `fix:`, `feat(frontend):`). NEVER `git push`. NEVER add a Claude co-author line.
- `pydantic_ai` may only be imported inside `src/agent/`. The `pypsa_app` package must not depend on it.
- Frontend gate: `npm run build` (runs `tsc -b && vitest run && vite build`) from `frontend/app/`. Lint is `npm run lint` (oxlint).
- Frontend imports use the `@/` alias. Feature code lives in `src/features/`, API access in `src/lib/api/`.
- All new API schema types reach the frontend only via `npm run gen:api` regeneration, never hand-written in `schema.d.ts`.
- Python tests run with `uv run pytest`. `asyncio_mode = "auto"` is set, so async test functions need no decorator.

## File Structure

```
src/pypsa_app/backend/
  settings.py                      # modify: Agent category fields + agent_enabled
  models.py                        # modify: AgentSession, AgentMessage
  alembic/versions/0010_agent_tables.py   # create
  schemas/agent.py                 # create: parts union + request/response schemas
  schemas/version.py               # modify: agent_enabled flag
  utils/agent_token.py             # create: mint/verify turn tokens
  services/agent_report.py         # create: markdown -> ReportContent
  services/agent_client.py         # create: SSE client for the agent service
  services/agent_turns.py          # create: turn buffer registry + turn runner
  api/routes/agent/__init__.py     # create: router composition
  api/routes/agent/sessions.py     # create: sessions CRUD + messages + events SSE + cancel
  api/routes/agent/backchannel.py  # create: turn-token endpoints (reports, networks)
  api/routes/version.py            # modify
  main.py                          # modify: mount router, AgentServiceError handler
src/agent/
  __init__.py                      # create
  schemas.py                       # create: TurnRequest, ModelConfig, AppConfig
  llm.py                           # create: build_model
  tools.py                         # create: Agent + tools + TurnDeps
  loop.py                          # create: turn_events SSE generator
  main.py                          # create: FastAPI app, POST /turns
tests/
  test_agent_token.py, test_agent_report_markdown.py, test_agent_client.py,
  test_agent_turns.py, test_agent_routes.py, test_agent_service_loop.py   # create
frontend/app/src/
  features/reports/markdown.tsx    # modify: headings + fenced code
  lib/api/client.ts                # modify: type aliases
  lib/api/queries.ts               # modify: agent hooks
  lib/api/agent-stream.ts          # create: typed SSE turn hook
  stores/auth.tsx                  # modify: agentEnabled
  features/assistant/AssistantPage.tsx  # create
  App.tsx, components/shell/Sidebar.tsx, components/palette/commands.ts  # modify
compose/compose.services.yaml, compose/.env.local, Dockerfile, pyproject.toml  # modify
```

---

### Task 1: Agent settings

**Files:**
- Modify: `src/pypsa_app/backend/settings.py` (after the `snakedispatch_backends` field, around line 172)
- Test: `tests/test_agent_settings.py`

**Interfaces:**
- Produces: `settings.agent_service_url: str | None`, `settings.agent_service_secret: str | None`, `settings.agent_llm_provider: Literal["anthropic","openai","openai_compatible"]`, `settings.agent_llm_model: str`, `settings.agent_llm_api_key: str | None`, `settings.agent_llm_base_url: str | None`, `settings.agent_turn_timeout: int`, `settings.agent_enabled: bool` (property).

- [ ] **Step 1: Write the failing test**

```python
"""Agent settings resolution."""

from pypsa_app.backend.settings import Settings


def test_agent_disabled_by_default() -> None:
    s = Settings()
    assert s.agent_enabled is False


def test_agent_enabled_requires_url_and_secret() -> None:
    assert Settings(agent_service_url="http://agent:8000").agent_enabled is False
    assert Settings(agent_service_secret="x").agent_enabled is False
    s = Settings(agent_service_url="http://agent:8000", agent_service_secret="x")
    assert s.agent_enabled is True
    assert s.agent_llm_provider == "anthropic"
    assert s.agent_turn_timeout == 600
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_settings.py -v`
Expected: FAIL with `ValidationError` or `AttributeError: agent_enabled`

- [ ] **Step 3: Add the settings fields**

In `src/pypsa_app/backend/settings.py`, add `Literal` to the `typing` import, then insert after the `snakedispatch_backends` field block:

```python
    # Agent
    agent_service_url: str | None = Field(
        default=None,
        description=(
            "URL of the agent service (e.g. http://agent:8000). "
            "Unset disables the assistant."
        ),
        json_schema_extra={"category": "Agent"},
    )
    agent_service_secret: str | None = Field(
        default=None,
        description="Shared secret signing turn tokens for the agent back-channel.",
        json_schema_extra={"category": "Agent", "depends_on": "agent_service_url"},
    )
    agent_llm_provider: Literal["anthropic", "openai", "openai_compatible"] = Field(
        default="anthropic",
        description="LLM provider the agent service should use.",
        json_schema_extra={"category": "Agent", "depends_on": "agent_service_url"},
    )
    agent_llm_model: str = Field(
        default="claude-sonnet-4-5",
        description="Model name passed to the provider.",
        json_schema_extra={"category": "Agent", "depends_on": "agent_service_url"},
    )
    agent_llm_api_key: str | None = Field(
        default=None,
        description="API key for the LLM provider. Optional for local endpoints.",
        json_schema_extra={"category": "Agent", "depends_on": "agent_service_url"},
    )
    agent_llm_base_url: str | None = Field(
        default=None,
        description="Base URL for openai_compatible providers (e.g. Ollama).",
        json_schema_extra={"category": "Agent", "depends_on": "agent_service_url"},
    )
    agent_turn_timeout: int = Field(
        default=600,
        description="Wall clock limit in seconds for one agent turn.",
        json_schema_extra={"category": "Agent", "depends_on": "agent_service_url"},
    )

    @property
    def agent_enabled(self) -> bool:
        """The assistant needs both a service to call and a secret to sign with."""
        return bool(self.agent_service_url and self.agent_service_secret)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_settings.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/settings.py tests/test_agent_settings.py
git commit -m "feat(backend): agent settings category"
```

---

### Task 2: AgentSession and AgentMessage models with migration

**Files:**
- Modify: `src/pypsa_app/backend/models.py` (append after the `Report` model, around line 325)
- Create: `src/pypsa_app/backend/alembic/versions/0010_agent_tables.py`
- Test: `tests/test_agent_models.py`

**Interfaces:**
- Produces: `AgentSession(id, user_id, owner, name, created_at, updated_at)`, `AgentMessage(id, session_id, role, parts, status, input_tokens, output_tokens, created_at)`. Role values `"user" | "assistant"`. Status values `"complete" | "streaming" | "error" | "cancelled"`. Both stored as `String(16)`. The API layer validates values, so no native enum migration is needed.

- [ ] **Step 1: Write the failing test**

```python
"""Agent session and message persistence."""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentMessage, AgentSession, User


def test_agent_session_roundtrip(db_session: Session, test_user: User) -> None:
    session = AgentSession(user_id=test_user.id, name="My analysis")
    db_session.add(session)
    db_session.flush()

    msg = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
    )
    db_session.add(msg)
    db_session.commit()

    loaded = db_session.get(AgentSession, session.id)
    assert loaded is not None
    assert loaded.messages[0].role == "user"
    assert loaded.messages[0].status == "complete"


def test_delete_session_cascades_messages(db_session: Session, test_user: User) -> None:
    session = AgentSession(user_id=test_user.id, name="x")
    db_session.add(session)
    db_session.flush()
    db_session.add(AgentMessage(session_id=session.id, role="user", parts={}))
    db_session.commit()

    db_session.delete(db_session.get(AgentSession, session.id))
    db_session.commit()
    assert db_session.query(AgentMessage).count() == 0
```

Check `tests/conftest.py` for the exact fixture names for a migrated session and a user (`db_session` and `test_user` are the expected names, adjust to what exists, e.g. a fixture creating a `User(username=..., role=UserRole.USER)`).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_models.py -v`
Expected: FAIL with `ImportError: cannot import name 'AgentMessage'`

- [ ] **Step 3: Add the models**

Append to `src/pypsa_app/backend/models.py`:

```python
class AgentSession(Base):
    """One assistant conversation. Messages are the content, this is the handle."""

    __tablename__ = "agent_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    owner: Mapped["User"] = relationship(foreign_keys=[user_id])

    name: Mapped[str] = mapped_column(String(255), default="New session")

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=_utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
        nullable=False,
    )

    messages: Mapped[list["AgentMessage"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="AgentMessage.created_at",
    )


class AgentMessage(Base):
    """One chat message. Plain strings for role and status.

    The schemas layer validates the values, which keeps the migration free of
    native enum types.
    """

    __tablename__ = "agent_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"),
        index=True,
    )
    session: Mapped["AgentSession"] = relationship(back_populates="messages")

    role: Mapped[str] = mapped_column(String(16))
    # Validated as AgentMessageParts at the API boundary, stored opaque.
    parts: Mapped[Any] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="complete")
    input_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    output_tokens: Mapped[int | None] = mapped_column(Integer, default=None)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=_utcnow, server_default=func.now(), nullable=False
    )
```

- [ ] **Step 4: Write the migration**

Create `src/pypsa_app/backend/alembic/versions/0010_agent_tables.py`:

```python
"""Agent sessions and messages for the assistant chat.

Revision ID: 0010
Revises: 0009
Create Date: 2026-08-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_agent_sessions_user_id", "agent_sessions", ["user_id"])

    op.create_table(
        "agent_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("parts", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_agent_messages_session_id", "agent_messages", ["session_id"])


def downgrade() -> None:
    op.drop_table("agent_messages")
    op.drop_table("agent_sessions")
```

- [ ] **Step 5: Run tests, including migration tests**

Run: `uv run pytest tests/test_agent_models.py tests/test_migrations.py -v`
Expected: PASS (pytest-alembic walks the new revision)

- [ ] **Step 6: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/models.py src/pypsa_app/backend/alembic/versions/0010_agent_tables.py tests/test_agent_models.py
git commit -m "feat(backend): agent session and message tables"
```

---

### Task 3: Message parts and API schemas

**Files:**
- Create: `src/pypsa_app/backend/schemas/agent.py`
- Test: `tests/test_agent_schemas.py`

**Interfaces:**
- Produces: `TextPart`, `ToolCallPart`, `ReportRefPart`, `MessagePart` (discriminated union on `type`), `AgentMessageParts(version=1, parts=[])`, `AgentSessionResponse`, `AgentSessionCreate`, `AgentMessageResponse`, `AgentMessageCreate(content)`, `TurnStartedResponse(message_id)`, `AgentReportCreate(name, markdown)`, `AgentReportCreatedResponse(report_id, name)`.

- [ ] **Step 1: Write the failing test**

```python
"""Agent message part validation."""

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.agent import AgentMessageParts


def test_parts_roundtrip() -> None:
    raw = {
        "version": 1,
        "parts": [
            {"type": "text", "text": "hello"},
            {"type": "tool-call", "id": "t1", "name": "list_networks", "args": {}, "summary": "2 networks"},
            {"type": "report-ref", "report_id": "8a3a2e6e-0000-0000-0000-000000000000", "name": "My report"},
        ],
    }
    parsed = AgentMessageParts.model_validate(raw)
    assert parsed.parts[1].name == "list_networks"


def test_unknown_part_type_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentMessageParts.model_validate({"version": 1, "parts": [{"type": "bogus"}]})
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_schemas.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write the schemas**

Create `src/pypsa_app/backend/schemas/agent.py`:

```python
"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TextPart(BaseModel):
    type: Literal["text"]
    text: str = ""


class ToolCallPart(BaseModel):
    type: Literal["tool-call"]
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""


class ReportRefPart(BaseModel):
    type: Literal["report-ref"]
    report_id: UUID
    name: str


MessagePart = Annotated[TextPart | ToolCallPart | ReportRefPart, Field(discriminator="type")]


class AgentMessageParts(BaseModel):
    """Everything one message displays. Versioned, a stored blob outlives this code."""

    version: Literal[1] = 1
    parts: list[MessagePart] = Field(default_factory=list)


MessageRole = Literal["user", "assistant"]
MessageStatus = Literal["complete", "streaming", "error", "cancelled"]


class AgentSessionResponse(BaseModel):
    id: UUID
    name: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentSessionCreate(BaseModel):
    name: str = Field(default="New session", min_length=1, max_length=255)


class AgentMessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    parts: AgentMessageParts
    status: MessageStatus
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=32_000)


class TurnStartedResponse(BaseModel):
    message_id: UUID


class AgentReportCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    markdown: str = Field(max_length=200_000)


class AgentReportCreatedResponse(BaseModel):
    report_id: UUID
    name: str
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_schemas.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/schemas/agent.py tests/test_agent_schemas.py
git commit -m "feat(backend): agent chat schemas"
```

---

### Task 4: Turn token mint and verify

**Files:**
- Create: `src/pypsa_app/backend/utils/agent_token.py`
- Test: `tests/test_agent_token.py`

**Interfaces:**
- Produces: `mint_turn_token(user_id: UUID, turn_id: UUID) -> str` and `verify_turn_token(token: str) -> TurnTokenData | None` where `TurnTokenData` is a `NamedTuple(user_id: UUID, turn_id: UUID)`. Uses `settings.agent_service_secret` and expires after `settings.agent_turn_timeout + 60` seconds.

- [ ] **Step 1: Write the failing test**

```python
"""Turn token signing."""

import uuid

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.utils.agent_token import mint_turn_token, verify_turn_token


def test_roundtrip(monkeypatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "test-secret")
    user_id, turn_id = uuid.uuid4(), uuid.uuid4()
    token = mint_turn_token(user_id, turn_id)
    data = verify_turn_token(token)
    assert data is not None
    assert data.user_id == user_id
    assert data.turn_id == turn_id


def test_tampered_token_rejected(monkeypatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "test-secret")
    token = mint_turn_token(uuid.uuid4(), uuid.uuid4())
    assert verify_turn_token(token[:-2] + "xx") is None


def test_wrong_secret_rejected(monkeypatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "one")
    token = mint_turn_token(uuid.uuid4(), uuid.uuid4())
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "two")
    assert verify_turn_token(token) is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_token.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write the implementation**

Create `src/pypsa_app/backend/utils/agent_token.py`:

```python
"""Short lived signed tokens for the agent back-channel.

The app mints one per turn. The agent service echoes it on API calls, which
authorizes those calls as the turn's user without a stored credential.
"""

import uuid
from typing import NamedTuple

from itsdangerous import BadSignature, URLSafeTimedSerializer

from pypsa_app.backend.settings import settings


class TurnTokenData(NamedTuple):
    user_id: uuid.UUID
    turn_id: uuid.UUID


def _serializer() -> URLSafeTimedSerializer:
    if not settings.agent_service_secret:
        msg = "agent_service_secret is not configured"
        raise RuntimeError(msg)
    return URLSafeTimedSerializer(settings.agent_service_secret, salt="agent-turn")


def mint_turn_token(user_id: uuid.UUID, turn_id: uuid.UUID) -> str:
    return _serializer().dumps({"user_id": str(user_id), "turn_id": str(turn_id)})


def verify_turn_token(token: str) -> TurnTokenData | None:
    """Return the token payload, or None for anything invalid or expired."""
    max_age = settings.agent_turn_timeout + 60
    try:
        data = _serializer().loads(token, max_age=max_age)
        return TurnTokenData(uuid.UUID(data["user_id"]), uuid.UUID(data["turn_id"]))
    except (BadSignature, KeyError, ValueError):
        return None
```

`BadSignature` is the base of `SignatureExpired`, so one except covers both.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_token.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/utils/agent_token.py tests/test_agent_token.py
git commit -m "feat(backend): signed agent turn tokens"
```

---

### Task 5: Markdown to ReportContent converter

**Files:**
- Create: `src/pypsa_app/backend/services/agent_report.py`
- Test: `tests/test_agent_report_markdown.py`

**Interfaces:**
- Produces: `markdown_to_report_content(markdown: str) -> ReportContent`. Splits on `## ` headings into `Section`s each holding one `TextBlock`. A leading `# ` line is dropped (the report name arrives separately). Text before the first `## ` becomes an untitled section.

- [ ] **Step 1: Write the failing test**

```python
"""Markdown to report content conversion."""

from pypsa_app.backend.services.agent_report import markdown_to_report_content


def test_sections_split_on_h2() -> None:
    md = "# Title\nIntro text.\n\n## Findings\nSome findings.\n\n## Conclusion\nDone."
    content = markdown_to_report_content(md)
    assert content.version == 2
    titles = [s.title for s in content.sections]
    assert titles == ["", "Findings", "Conclusion"]
    assert content.sections[0].blocks[0].text == "Intro text."
    assert content.sections[1].blocks[0].text == "Some findings."


def test_empty_markdown_yields_one_empty_section() -> None:
    content = markdown_to_report_content("")
    assert len(content.sections) == 1
    assert content.sections[0].blocks[0].text == ""


def test_block_ids_are_unique() -> None:
    content = markdown_to_report_content("## A\nx\n## B\ny")
    ids = [b.id for s in content.sections for b in s.blocks] + [s.id for s in content.sections]
    assert len(ids) == len(set(ids))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_report_markdown.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write the implementation**

Create `src/pypsa_app/backend/services/agent_report.py`:

```python
"""Turn agent markdown into a report document.

Kept dumb on purpose. Headings become sections and everything else is prose in
text blocks. Chart and KPI fences can come later since the schema has them.
"""

import uuid

from pypsa_app.backend.schemas.report import ReportContent, Section, TextBlock


def _block_id() -> str:
    return uuid.uuid4().hex[:8]


def _section(title: str, lines: list[str]) -> Section:
    text = "\n".join(lines).strip()
    return Section(
        id=_block_id(),
        title=title,
        blocks=[TextBlock(type="text", id=_block_id(), text=text)],
    )


def markdown_to_report_content(markdown: str) -> ReportContent:
    sections: list[Section] = []
    title = ""
    buf: list[str] = []
    started = False

    for line in markdown.splitlines():
        if line.startswith("# ") and not started and not buf:
            # The document title duplicates the report name, drop it.
            continue
        if line.startswith("## "):
            if started or any(entry.strip() for entry in buf):
                sections.append(_section(title, buf))
            title = line[3:].strip()
            buf = []
            started = True
            continue
        buf.append(line)

    sections.append(_section(title, buf))
    return ReportContent(sections=sections)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_report_markdown.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/services/agent_report.py tests/test_agent_report_markdown.py
git commit -m "feat(backend): markdown to report content converter"
```

---

### Task 6: Agent service client

**Files:**
- Create: `src/pypsa_app/backend/services/agent_client.py`
- Modify: `src/pypsa_app/backend/main.py` (import + exception handler next to the `SnakedispatchError` handler at line 339)
- Test: `tests/test_agent_client.py`

**Interfaces:**
- Produces: `AgentServiceError(status_code, detail)` (same shape as `SnakedispatchError`), `TurnEvent(event: str, data: dict)` dataclass, `async stream_turn(payload: dict) -> AsyncIterator[TurnEvent]` posting to `{settings.agent_service_url}/turns` and parsing SSE lines.
- Consumes: `settings.agent_service_url`, `settings.agent_turn_timeout`.

- [ ] **Step 1: Add respx to dev dependencies**

In `pyproject.toml` under `[project.optional-dependencies] dev`, add:

```toml
    "respx>=0.22,<0.23",
```

Run: `uv sync --extra dev --extra full`

- [ ] **Step 2: Write the failing test**

```python
"""Agent service SSE client."""

import httpx
import pytest
import respx

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.services.agent_client import AgentServiceError, stream_turn

SSE_BODY = (
    'event: text-delta\ndata: {"delta": "Hi"}\n\n'
    'event: done\ndata: {}\n\n'
)


@pytest.fixture(autouse=True)
def _agent_url(monkeypatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_url", "http://agent:8000")


@respx.mock
async def test_stream_turn_parses_events() -> None:
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(200, text=SSE_BODY, headers={"content-type": "text/event-stream"})
    )
    events = [e async for e in stream_turn({"session_id": "s"})]
    assert [(e.event, e.data) for e in events] == [
        ("text-delta", {"delta": "Hi"}),
        ("done", {}),
    ]


@respx.mock
async def test_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/turns").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn({})]
    assert err.value.status_code == 503


@respx.mock
async def test_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/turns").mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn({})]
    assert err.value.status_code == 502
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_client.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 4: Write the implementation**

Create `src/pypsa_app/backend/services/agent_client.py`:

```python
"""HTTP client for the agent service. Mirrors the Snakedispatch client shape."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import httpx

from pypsa_app.backend.settings import settings


class AgentServiceError(Exception):
    """Error communicating with the agent service."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


@dataclass
class TurnEvent:
    event: str
    data: dict[str, Any] = field(default_factory=dict)


async def stream_turn(payload: dict[str, Any]) -> AsyncIterator[TurnEvent]:
    """POST a turn and yield its SSE events as they arrive."""
    url = f"{(settings.agent_service_url or '').rstrip('/')}/turns"
    timeout = httpx.Timeout(10.0, read=None)
    try:
        async with (
            httpx.AsyncClient(timeout=timeout) as client,
            client.stream("POST", url, json=payload) as response,
        ):
            if response.status_code >= HTTPStatus.BAD_REQUEST:
                await response.aread()
                raise AgentServiceError(502, f"Agent service error: {response.text[:500]}")
            event_name = ""
            data_lines: list[str] = []
            async for line in response.aiter_lines():
                if line.startswith("event:"):
                    event_name = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[len("data:") :].strip())
                elif not line and event_name:
                    raw = "".join(data_lines) or "{}"
                    yield TurnEvent(event_name, json.loads(raw))
                    event_name = ""
                    data_lines = []
    except httpx.ConnectError as e:
        raise AgentServiceError(503, "Agent service is unreachable") from e
    except httpx.TimeoutException as e:
        raise AgentServiceError(504, "Agent service request timed out") from e
```

In `src/pypsa_app/backend/main.py`, add the import next to the Snakedispatch one and an identical handler inside `_add_exception_handlers`:

```python
from pypsa_app.backend.services.agent_client import AgentServiceError
```

```python
    @app.exception_handler(AgentServiceError)
    async def agent_service_exception_handler(
        request: Request, exc: AgentServiceError
    ) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
```

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_client.py -v`
Expected: PASS

- [ ] **Step 6: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add pyproject.toml uv.lock src/pypsa_app/backend/services/agent_client.py src/pypsa_app/backend/main.py tests/test_agent_client.py
git commit -m "feat(backend): agent service SSE client"
```

---

### Task 7: Turn buffer and turn runner

**Files:**
- Create: `src/pypsa_app/backend/services/agent_turns.py`
- Test: `tests/test_agent_turns.py`

**Interfaces:**
- Consumes: `stream_turn`, `TurnEvent`, `AgentServiceError` from Task 6. `new_session` from `pypsa_app.backend.database`. `AgentMessage` from Task 2. `mint_turn_token` from Task 4.
- Produces:
  - `class TurnBuffer` with `async append(event: TurnEvent)`, `async close()`, `async subscribe() -> AsyncIterator[TurnEvent]` (replays everything then tails until closed).
  - `get_buffer(message_id: UUID) -> TurnBuffer | None`
  - `start_turn(*, session_id: UUID, message_id: UUID, user_id: UUID, history: list[dict]) -> None` (creates buffer, spawns the asyncio task)
  - `cancel_turn(message_id: UUID) -> bool`

- [ ] **Step 1: Write the failing test**

```python
"""Turn buffer replay and turn runner persistence."""

import asyncio
import uuid

from sqlalchemy.orm import Session

import pypsa_app.backend.services.agent_turns as turns
from pypsa_app.backend.models import AgentMessage, AgentSession, User
from pypsa_app.backend.services.agent_client import TurnEvent
from pypsa_app.backend.services.agent_turns import TurnBuffer


async def test_buffer_replays_then_tails() -> None:
    buffer = TurnBuffer()
    await buffer.append(TurnEvent("text-delta", {"delta": "a"}))

    received: list[str] = []

    async def consume() -> None:
        async for event in buffer.subscribe():
            received.append(event.data.get("delta", event.event))

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    await buffer.append(TurnEvent("text-delta", {"delta": "b"}))
    await buffer.close()
    await asyncio.wait_for(task, 1)
    assert received == ["a", "b"]


async def test_run_turn_persists_message(db_session: Session, test_user: User, monkeypatch) -> None:
    session = AgentSession(user_id=test_user.id, name="x")
    db_session.add(session)
    db_session.flush()
    msg = AgentMessage(session_id=session.id, role="assistant", parts={}, status="streaming")
    db_session.add(msg)
    db_session.commit()

    async def fake_stream(payload):
        yield TurnEvent("text-delta", {"delta": "Hel"})  # codespell:ignore hel
        yield TurnEvent("text-delta", {"delta": "lo"})
        yield TurnEvent("tool-call", {"id": "t1", "name": "list_networks", "args": {}})
        yield TurnEvent("tool-result", {"id": "t1", "name": "list_networks", "summary": "2 networks"})
        yield TurnEvent("usage", {"input_tokens": 10, "output_tokens": 5})
        yield TurnEvent("done", {})

    monkeypatch.setattr(turns, "stream_turn", fake_stream)
    monkeypatch.setattr(
        "pypsa_app.backend.settings.settings.agent_service_secret", "test-secret"
    )

    turns.start_turn(
        session_id=session.id, message_id=msg.id, user_id=test_user.id, history=[]
    )
    await asyncio.wait_for(turns._tasks[msg.id], 5)

    db_session.expire_all()
    saved = db_session.get(AgentMessage, msg.id)
    assert saved.status == "complete"
    assert saved.output_tokens == 5
    types = [p["type"] for p in saved.parts["parts"]]
    assert types == ["text", "tool-call"]
    assert saved.parts["parts"][0]["text"] == "Hello"
    assert saved.parts["parts"][1]["summary"] == "2 networks"
```

The runner test needs the DB fixtures from Task 2 wired to the same engine `new_session()` uses. Check `tests/conftest.py`, the `db_engine` fixture already monkeypatches `settings.database_url`, and `new_session()` resolves the factory from it. If `new_session` caches a factory, look at `_session_factory` in `database.py` and reset it in the test via the same mechanism conftest uses.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_turns.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write the implementation**

Create `src/pypsa_app/backend/services/agent_turns.py`:

```python
"""Run agent turns in the background and buffer their events for the browser.

The buffer decouples event production from the SSE connection. A page reload
resubscribes and replays, and a closed tab does not kill the turn. In-memory
is fine for the single API process. Redis streams can replace this for
multi-process deployments behind the same interface.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.services.agent_client import (
    AgentServiceError,
    TurnEvent,
    stream_turn,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.agent_token import mint_turn_token

logger = logging.getLogger(__name__)


class TurnBuffer:
    """Append-only event list with replay-then-tail subscription."""

    def __init__(self) -> None:
        self._events: list[TurnEvent] = []
        self._cond = asyncio.Condition()
        self._closed = False

    async def append(self, event: TurnEvent) -> None:
        async with self._cond:
            self._events.append(event)
            self._cond.notify_all()

    async def close(self) -> None:
        async with self._cond:
            self._closed = True
            self._cond.notify_all()

    async def subscribe(self) -> AsyncIterator[TurnEvent]:
        index = 0
        while True:
            async with self._cond:
                while index >= len(self._events) and not self._closed:
                    await self._cond.wait()
                if index >= len(self._events) and self._closed:
                    return
                event = self._events[index]
                index += 1
            yield event


_buffers: dict[uuid.UUID, TurnBuffer] = {}
_tasks: dict[uuid.UUID, asyncio.Task[None]] = {}


def get_buffer(message_id: uuid.UUID) -> TurnBuffer | None:
    return _buffers.get(message_id)


def cancel_turn(message_id: uuid.UUID) -> bool:
    task = _tasks.get(message_id)
    if task is None or task.done():
        return False
    task.cancel()
    return True


def start_turn(
    *,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, str]],
) -> None:
    """Spawn the background task streaming one turn from the agent service."""
    buffer = TurnBuffer()
    _buffers[message_id] = buffer
    task = asyncio.get_running_loop().create_task(
        _run_turn(
            session_id=session_id,
            message_id=message_id,
            user_id=user_id,
            history=history,
            buffer=buffer,
        )
    )
    _tasks[message_id] = task


def _build_payload(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "session_id": str(session_id),
        "messages": history,
        "model": {
            "provider": settings.agent_llm_provider,
            "model": settings.agent_llm_model,
            "api_key": settings.agent_llm_api_key,
            "base_url": settings.agent_llm_base_url,
        },
        "app": {
            "base_url": settings.base_url,
            "turn_token": mint_turn_token(user_id, message_id),
        },
    }


class _PartsAccumulator:
    """Fold the event stream into the parts blob one message stores."""

    def __init__(self) -> None:
        self.parts: list[dict[str, Any]] = []
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None
        self.status = "complete"

    def take(self, event: TurnEvent) -> None:
        if event.event == "text-delta":
            if self.parts and self.parts[-1]["type"] == "text":
                self.parts[-1]["text"] += event.data.get("delta", "")
            else:
                self.parts.append({"type": "text", "text": event.data.get("delta", "")})
        elif event.event == "tool-call":
            self.parts.append(
                {
                    "type": "tool-call",
                    "id": event.data.get("id", ""),
                    "name": event.data.get("name", ""),
                    "args": event.data.get("args", {}),
                    "summary": "",
                }
            )
        elif event.event == "tool-result":
            for part in self.parts:
                if part["type"] == "tool-call" and part["id"] == event.data.get("id"):
                    part["summary"] = event.data.get("summary", "")
        elif event.event == "report-created":
            self.parts.append(
                {
                    "type": "report-ref",
                    "report_id": event.data.get("report_id", ""),
                    "name": event.data.get("name", ""),
                }
            )
        elif event.event == "usage":
            self.input_tokens = event.data.get("input_tokens")
            self.output_tokens = event.data.get("output_tokens")
        elif event.event == "error":
            self.status = "error"


async def _run_turn(
    *,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, str]],
    buffer: TurnBuffer,
) -> None:
    acc = _PartsAccumulator()
    payload = _build_payload(session_id, message_id, user_id, history)
    try:
        async with asyncio.timeout(settings.agent_turn_timeout):
            async for event in stream_turn(payload):
                acc.take(event)
                await buffer.append(event)
    except asyncio.CancelledError:
        acc.status = "cancelled"
        await buffer.append(TurnEvent("error", {"kind": "cancelled", "message": "Turn cancelled"}))
    except TimeoutError:
        acc.status = "error"
        await buffer.append(TurnEvent("error", {"kind": "timeout", "message": "Turn timed out"}))
    except AgentServiceError as e:
        acc.status = "error"
        await buffer.append(TurnEvent("error", {"kind": "service", "message": e.detail}))
    except Exception:
        logger.exception("Agent turn failed", extra={"message_id": str(message_id)})
        acc.status = "error"
        await buffer.append(TurnEvent("error", {"kind": "internal", "message": "Turn failed"}))
    finally:
        await buffer.append(TurnEvent("done", {}))
        await buffer.close()
        _persist(message_id, acc)
        _buffers.pop(message_id, None)
        _tasks.pop(message_id, None)


def _persist(message_id: uuid.UUID, acc: _PartsAccumulator) -> None:
    with new_session() as db:
        message = db.get(AgentMessage, message_id)
        if message is None:
            return
        message.parts = {"version": 1, "parts": acc.parts}
        message.status = acc.status
        message.input_tokens = acc.input_tokens
        message.output_tokens = acc.output_tokens
        db.commit()
```

Note `asyncio.CancelledError` is re-raised by convention after cleanup. Here the finally block runs first, then swallowing is acceptable because the task ends anyway. If ruff complains (`B036` or similar), append `raise` after the cancelled branch's buffer append and move persistence before it.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_turns.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/services/agent_turns.py tests/test_agent_turns.py
git commit -m "feat(backend): agent turn runner with replayable event buffer"
```

---

### Task 8: Back-channel routes (turn-token auth)

**Files:**
- Create: `src/pypsa_app/backend/api/routes/agent/__init__.py`
- Create: `src/pypsa_app/backend/api/routes/agent/backchannel.py`
- Test: `tests/test_agent_routes.py` (started here, extended in Task 9)

**Interfaces:**
- Consumes: `verify_turn_token` (Task 4), `markdown_to_report_content` (Task 5), schemas (Task 3), `get_db` from `pypsa_app.backend.api.deps`.
- Produces: dependency `get_turn_user(authorization) -> User`. Endpoints `POST /api/v1/agent/reports` (creates a `Report`, returns `AgentReportCreatedResponse`) and `GET /api/v1/agent/networks` (returns `[{"id", "name"}]` for networks owned by the turn user). Router package `agent.router` composed like `admin/__init__.py`.

- [ ] **Step 1: Write the failing test**

Look at an existing route test (e.g. `tests/test_reports.py`) for the app client fixture pattern (a `TestClient` built from `create_app` with `get_current_user_optional` overridden). Reuse that helper. Then:

```python
"""Agent route authorization and back-channel behavior."""

import uuid

from pypsa_app.backend.models import Report
from pypsa_app.backend.utils.agent_token import mint_turn_token


def test_backchannel_rejects_bad_token(agent_client) -> None:
    r = agent_client.post(
        "/api/v1/agent/reports",
        json={"name": "R", "markdown": "## A\nx"},
        headers={"Authorization": "Bearer garbage"},
    )
    assert r.status_code == 401


def test_backchannel_creates_report(agent_client, test_user, db_session) -> None:
    token = mint_turn_token(test_user.id, uuid.uuid4())
    r = agent_client.post(
        "/api/v1/agent/reports",
        json={"name": "Capacity study", "markdown": "## Findings\nWind dominates."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201
    body = r.json()
    report = db_session.get(Report, uuid.UUID(body["report_id"]))
    assert report is not None
    assert report.user_id == test_user.id
    assert report.content["sections"][0]["title"] == "Findings"


def test_backchannel_lists_networks(agent_client, test_user) -> None:
    token = mint_turn_token(test_user.id, uuid.uuid4())
    r = agent_client.get(
        "/api/v1/agent/networks", headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200
    assert isinstance(r.json(), list)
```

Add an `agent_client` fixture in this test file: build the app with `Settings(agent_service_url="http://agent:8000", agent_service_secret="test-secret", ...)` matching how other route tests construct their client, so the router mounts. The token helpers read the module singleton, so the fixture must also `monkeypatch.setattr(settings_module.settings, "agent_service_secret", "test-secret")` (and the url), the same way `tests/test_agent_token.py` does. The conditional mount line in `main.py` lands in Step 3 below and Task 9 only extends the router.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_routes.py -v`
Expected: FAIL with `ModuleNotFoundError` or 404

- [ ] **Step 3: Write the routes**

Create `src/pypsa_app/backend/api/routes/agent/backchannel.py`:

```python
"""Endpoints the agent service calls with a turn token.

The token embeds the turn's user, so these routes authorize as that user
without a session cookie or API key.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.models import Network, Report, User
from pypsa_app.backend.schemas.agent import (
    AgentReportCreate,
    AgentReportCreatedResponse,
)
from pypsa_app.backend.services.agent_report import markdown_to_report_content
from pypsa_app.backend.utils.agent_token import verify_turn_token

logger = logging.getLogger(__name__)

router = APIRouter()


def get_turn_user(
    authorization: Annotated[str, Header()],
    db: Session = Depends(get_db),
) -> User:
    """Resolve the Bearer turn token to its user. 401 on anything invalid."""
    token = authorization.removeprefix("Bearer ").strip()
    data = verify_turn_token(token)
    if data is None:
        raise HTTPException(401, "Invalid turn token")
    user = db.get(User, data.user_id)
    if user is None:
        raise HTTPException(401, "Invalid turn token")
    return user


@router.post("/reports", response_model=AgentReportCreatedResponse, status_code=201)
def create_agent_report(
    body: AgentReportCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_turn_user),
) -> AgentReportCreatedResponse:
    """Save agent markdown as a regular report owned by the turn's user."""
    content = markdown_to_report_content(body.markdown)
    report = Report(
        user_id=user.id, name=body.name, content=content.model_dump(mode="json")
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    logger.info(
        "Agent report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return AgentReportCreatedResponse(report_id=report.id, name=report.name)


@router.get("/networks")
def list_agent_networks(
    db: Session = Depends(get_db),
    user: User = Depends(get_turn_user),
) -> list[dict[str, str]]:
    """Minimal network listing for the agent. Owner scoped for now."""
    networks = db.scalars(select(Network).where(Network.user_id == user.id)).all()
    return [{"id": str(n.id), "name": n.name} for n in networks]
```

Before writing, check `models.py` for the `Network` ownership column name (`user_id`) and display name column (`name`). Adjust if they differ.

Create `src/pypsa_app/backend/api/routes/agent/__init__.py`:

```python
"""Agent routes (chat sessions and the service back-channel).

Combines sub-routers into a single `router` that `main.py` mounts under
`/api/v1/agent` when the agent is configured.
"""

from fastapi import APIRouter

from pypsa_app.backend.api.routes.agent import backchannel

router = APIRouter()
router.include_router(backchannel.router)

__all__ = ["router"]
```

For this task's tests, mount the router unconditionally is wrong. Instead give the `agent_client` fixture settings with agent fields set and add the conditional mount now in `main.py._include_routers` (Task 9 extends the router, the mount line lands once, here):

```python
    if settings.agent_enabled:
        app.include_router(agent.router, prefix=f"{API_V1_PREFIX}/agent", tags=["agent"])
```

with `agent` added to the `from pypsa_app.backend.api.routes import (...)` block.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_routes.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/api/routes/agent/ src/pypsa_app/backend/main.py tests/test_agent_routes.py
git commit -m "feat(backend): agent back-channel routes with turn token auth"
```

---

### Task 9: Session and chat routes plus version flag

**Files:**
- Create: `src/pypsa_app/backend/api/routes/agent/sessions.py`
- Modify: `src/pypsa_app/backend/api/routes/agent/__init__.py` (include sessions router)
- Modify: `src/pypsa_app/backend/schemas/version.py` and `src/pypsa_app/backend/api/routes/version.py` (add `agent_enabled`)
- Test: extend `tests/test_agent_routes.py`

**Interfaces:**
- Consumes: `get_active_user` from `pypsa_app.backend.api.deps`, models (Task 2), schemas (Task 3), `start_turn`/`get_buffer`/`cancel_turn` (Task 7).
- Produces endpoints (all cookie/API-key authed via `get_active_user`, all session access owner-only with 404 on other users' sessions):
  - `GET /api/v1/agent/sessions/` -> `list[AgentSessionResponse]` (updated_at desc)
  - `POST /api/v1/agent/sessions/` -> `AgentSessionResponse` (201)
  - `DELETE /api/v1/agent/sessions/{session_id}` -> 204
  - `GET /api/v1/agent/sessions/{session_id}/messages` -> `list[AgentMessageResponse]`
  - `POST /api/v1/agent/sessions/{session_id}/messages` (body `AgentMessageCreate`) -> `TurnStartedResponse` (409 if a turn is already streaming in the session)
  - `GET /api/v1/agent/sessions/{session_id}/events?message={message_id}` -> SSE
  - `POST /api/v1/agent/sessions/{session_id}/cancel` -> `{"cancelled": bool}`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_agent_routes.py`:

```python
def _create_session(agent_client) -> str:
    r = agent_client.post("/api/v1/agent/sessions/", json={"name": "chat"})
    assert r.status_code == 201
    return r.json()["id"]


def test_session_crud(agent_client) -> None:
    session_id = _create_session(agent_client)
    listed = agent_client.get("/api/v1/agent/sessions/").json()
    assert [s["id"] for s in listed] == [session_id]
    assert agent_client.delete(f"/api/v1/agent/sessions/{session_id}").status_code == 204
    assert agent_client.get("/api/v1/agent/sessions/").json() == []


def test_other_users_session_is_404(agent_client, other_user_client) -> None:
    session_id = _create_session(agent_client)
    r = other_user_client.get(f"/api/v1/agent/sessions/{session_id}/messages")
    assert r.status_code == 404


def test_post_message_starts_turn(agent_client, monkeypatch) -> None:
    started: dict = {}

    def fake_start_turn(**kwargs) -> None:
        started.update(kwargs)

    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.agent.sessions.start_turn", fake_start_turn
    )
    session_id = _create_session(agent_client)
    r = agent_client.post(
        f"/api/v1/agent/sessions/{session_id}/messages", json={"content": "hello"}
    )
    assert r.status_code == 200
    assert started["history"] == [{"role": "user", "content": "hello"}]

    messages = agent_client.get(f"/api/v1/agent/sessions/{session_id}/messages").json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["status"] == "streaming"
    assert messages[1]["id"] == r.json()["message_id"]


def test_second_message_while_streaming_conflicts(agent_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.agent.sessions.start_turn", lambda **kw: None
    )
    session_id = _create_session(agent_client)
    agent_client.post(f"/api/v1/agent/sessions/{session_id}/messages", json={"content": "a"})
    r = agent_client.post(f"/api/v1/agent/sessions/{session_id}/messages", json={"content": "b"})
    assert r.status_code == 409


def test_events_for_finished_turn_replays_done(agent_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.agent.sessions.start_turn", lambda **kw: None
    )
    session_id = _create_session(agent_client)
    r = agent_client.post(f"/api/v1/agent/sessions/{session_id}/messages", json={"content": "a"})
    message_id = r.json()["message_id"]
    with agent_client.stream(
        "GET", f"/api/v1/agent/sessions/{session_id}/events?message={message_id}"
    ) as resp:
        body = "".join(chunk for chunk in resp.iter_text())
    assert "event: done" in body


def test_version_reports_agent_enabled(agent_client) -> None:
    assert agent_client.get("/api/v1/version/").json()["agent_enabled"] is True
```

The `other_user_client` fixture builds a second client whose `get_current_user_optional` override returns a different user. Copy the pattern from `tests/test_resource_authorization.py`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_agent_routes.py -v`
Expected: new tests FAIL with 404

- [ ] **Step 3: Write the sessions router**

Create `src/pypsa_app/backend/api/routes/agent/sessions.py`:

```python
"""Assistant chat sessions. Owner-only, refusals are 404 like other resources."""

import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db
from pypsa_app.backend.models import AgentMessage, AgentSession, User, _utcnow
from pypsa_app.backend.schemas.agent import (
    AgentMessageCreate,
    AgentMessageResponse,
    AgentSessionCreate,
    AgentSessionResponse,
    TurnStartedResponse,
)
from pypsa_app.backend.services.agent_turns import cancel_turn, get_buffer, start_turn

router = APIRouter()


def _owned_session(db: Session, user: User, session_id: uuid.UUID) -> AgentSession:
    session = db.get(AgentSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(404, "Session not found")
    return session


@router.get("/sessions/", response_model=list[AgentSessionResponse])
def list_sessions(
    db: Session = Depends(get_db), user: User = Depends(get_active_user)
) -> list[AgentSession]:
    return list(
        db.scalars(
            select(AgentSession)
            .where(AgentSession.user_id == user.id)
            .order_by(AgentSession.updated_at.desc())
        )
    )


@router.post("/sessions/", response_model=AgentSessionResponse, status_code=201)
def create_session(
    body: AgentSessionCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> AgentSession:
    session = AgentSession(user_id=user.id, name=body.name)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> None:
    db.delete(_owned_session(db, user, session_id))
    db.commit()


@router.get("/sessions/{session_id}/messages", response_model=list[AgentMessageResponse])
def list_messages(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> list[AgentMessage]:
    return list(_owned_session(db, user, session_id).messages)


def _history(session: AgentSession) -> list[dict[str, str]]:
    """Prior turns as plain role and text, the payload the agent service takes."""
    history: list[dict[str, str]] = []
    for message in session.messages:
        if message.status not in {"complete"} and message.role == "assistant":
            continue
        text = "".join(
            p.get("text", "")
            for p in (message.parts or {}).get("parts", [])
            if p.get("type") == "text"
        )
        if text:
            history.append({"role": message.role, "content": text})
    return history


@router.post("/sessions/{session_id}/messages", response_model=TurnStartedResponse)
async def post_message(
    session_id: uuid.UUID,
    body: AgentMessageCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> TurnStartedResponse:
    """Async on purpose. start_turn needs the running event loop, and a sync
    route would execute in a threadpool thread without one."""
    session = _owned_session(db, user, session_id)
    streaming = any(m.status == "streaming" for m in session.messages)
    if streaming:
        raise HTTPException(409, "A turn is already running in this session")

    user_message = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": body.content}]},
    )
    assistant_message = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add_all([user_message, assistant_message])
    session.updated_at = _utcnow()
    db.commit()
    db.refresh(session)

    history = _history(session)
    start_turn(
        session_id=session.id,
        message_id=assistant_message.id,
        user_id=user.id,
        history=history,
    )
    return TurnStartedResponse(message_id=assistant_message.id)


@router.get("/sessions/{session_id}/events")
def stream_events(
    session_id: uuid.UUID,
    message: uuid.UUID = Query(),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> StreamingResponse:
    """SSE for one turn. Replays the buffer, or a bare done for finished turns."""
    _owned_session(db, user, session_id)
    buffer = get_buffer(message)

    async def generate() -> AsyncIterator[str]:
        if buffer is None:
            yield "event: done\ndata: {}\n\n"
            return
        async for event in buffer.subscribe():
            yield f"event: {event.event}\ndata: {json.dumps(event.data)}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.post("/sessions/{session_id}/cancel")
async def cancel(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> dict[str, bool]:
    """Async so task.cancel() runs on the event loop that owns the task."""
    session = _owned_session(db, user, session_id)
    cancelled = any(
        cancel_turn(m.id) for m in session.messages if m.status == "streaming"
    )
    return {"cancelled": cancelled}
```

In `agent/__init__.py`, add `sessions` to the import and `router.include_router(sessions.router)` before the backchannel include.

In `schemas/version.py`, add `agent_enabled: bool` to `VersionResponse`. In `routes/version.py`, add `agent_enabled=settings.agent_enabled` to the constructor call.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_agent_routes.py -v`
Expected: PASS. Also run `uv run pytest tests/test_app_wiring.py -v` to confirm mounting behaves.

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/pypsa_app/backend/api/routes/agent/ src/pypsa_app/backend/schemas/version.py src/pypsa_app/backend/api/routes/version.py tests/test_agent_routes.py
git commit -m "feat(backend): agent chat session routes with SSE turn events"
```

---

### Task 10: Agent service package scaffold with model builder

**Files:**
- Modify: `pyproject.toml` (new optional dependency group `agent`)
- Create: `src/agent/__init__.py`, `src/agent/schemas.py`, `src/agent/llm.py`, `src/agent/main.py` (health only for now)
- Test: `tests/test_agent_service_llm.py`

**Interfaces:**
- Produces: `ModelConfig(provider, model, api_key, base_url)`, `AppConfig(base_url, turn_token)`, `ChatMessage(role, content)`, `TurnRequest(session_id, messages, model, app)`, `build_model(config: ModelConfig) -> Model`. FastAPI `app` in `agent.main` with `GET /health`.

- [ ] **Step 1: Add the dependency group**

In `pyproject.toml` under `[project.optional-dependencies]`:

```toml
agent = [
    "pydantic-ai-slim[anthropic,openai]>=2,<3",
]
```

Run: `uv sync --extra dev --extra full --extra agent`

- [ ] **Step 2: Verify the installed PydanticAI API surface**

Run and read the output. The plan's later code assumes these succeed:

```bash
uv run python -c "
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
import inspect
print(inspect.signature(OpenAIProvider.__init__))
print(inspect.signature(AnthropicProvider.__init__))
"
```

If an import path differs (e.g. `OpenAIChatModel` is named `OpenAIModel` in the installed version), adjust the code in this and later tasks to the installed names. Record any deviation in the commit message body.

- [ ] **Step 3: Write the failing test**

```python
"""Model construction per provider config."""

from agent.llm import build_model
from agent.schemas import ModelConfig


def test_anthropic_model() -> None:
    model = build_model(ModelConfig(provider="anthropic", model="claude-sonnet-4-5", api_key="k"))
    assert "claude" in model.model_name


def test_openai_compatible_model_uses_base_url() -> None:
    config = ModelConfig(
        provider="openai_compatible",
        model="llama3",
        base_url="http://localhost:11434/v1",
    )
    model = build_model(config)
    assert model.model_name == "llama3"
```

- [ ] **Step 4: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_service_llm.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent'`

- [ ] **Step 5: Write the package**

`src/agent/__init__.py`:

```python
"""Agent service. Runs the assistant loop for pypsa-app.

Lives in the same repo and image but is its own FastAPI app, started with
`uvicorn agent.main:app`. It talks to exactly two things, the pypsa-app API
and the LLM provider.
"""
```

`src/agent/schemas.py`:

```python
"""Wire schemas between pypsa-app and the agent service."""

from typing import Literal

from pydantic import BaseModel, Field


class ModelConfig(BaseModel):
    provider: Literal["anthropic", "openai", "openai_compatible"]
    model: str
    api_key: str | None = None
    base_url: str | None = None


class AppConfig(BaseModel):
    base_url: str
    turn_token: str


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class TurnRequest(BaseModel):
    session_id: str
    messages: list[ChatMessage] = Field(min_length=1)
    model: ModelConfig
    app: AppConfig
```

`src/agent/llm.py`:

```python
"""Build a PydanticAI model from the per-turn config."""

from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider

from agent.schemas import ModelConfig


def build_model(config: ModelConfig) -> Model:
    if config.provider == "anthropic":
        return AnthropicModel(
            config.model, provider=AnthropicProvider(api_key=config.api_key)
        )
    # openai and openai_compatible differ only in base_url.
    provider = OpenAIProvider(
        api_key=config.api_key or "unused", base_url=config.base_url
    )
    return OpenAIChatModel(config.model, provider=provider)
```

`src/agent/main.py` (health only, `/turns` lands in Task 11):

```python
"""Agent service FastAPI app."""

from fastapi import FastAPI

app = FastAPI(title="pypsa-app agent service")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
```

- [ ] **Step 6: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_service_llm.py -v`
Expected: PASS

- [ ] **Step 7: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add pyproject.toml uv.lock src/agent/ tests/test_agent_service_llm.py
git commit -m "feat(agent): service scaffold with provider-agnostic model builder"
```

---

### Task 11: Agent loop, tools, and the /turns endpoint

**Files:**
- Create: `src/agent/tools.py`, `src/agent/loop.py`
- Modify: `src/agent/main.py`
- Test: `tests/test_agent_service_loop.py`

**Interfaces:**
- Consumes: `build_model`, schemas from Task 10. The app back-channel endpoints from Task 8 (`GET {app}/api/v1/agent/networks`, `POST {app}/api/v1/agent/reports`).
- Produces: `agent` (module-level PydanticAI `Agent[TurnDeps, str]`) with tools `list_networks` and `save_report`. `turn_events(request: TurnRequest) -> AsyncIterator[str]` yielding SSE-framed strings. `POST /turns` returning `StreamingResponse`. SSE vocabulary exactly: `text-delta {delta}`, `tool-call {id, name, args}`, `tool-result {id, name, summary}`, `report-created {report_id, name}`, `usage {input_tokens, output_tokens}`, `error {kind, message}`, `done {}`.

- [ ] **Step 1: Write the failing test**

```python
"""The loop translates a PydanticAI run into the SSE event protocol."""

import json

import httpx
import respx
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from agent.loop import turn_events
from agent.schemas import AppConfig, ChatMessage, ModelConfig, TurnRequest
from agent.tools import agent


def _request() -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        messages=[ChatMessage(role="user", content="list my networks")],
        model=ModelConfig(provider="anthropic", model="claude-sonnet-4-5", api_key="k"),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


def _parse(events: list[str]) -> list[tuple[str, dict]]:
    parsed = []
    for chunk in events:
        lines = chunk.strip().splitlines()
        name = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        parsed.append((name, data))
    return parsed


@respx.mock
async def test_plain_text_turn() -> None:
    with agent.override(model=TestModel(call_tools=[], custom_output_text="Hello there")):
        events = _parse([e async for e in turn_events(_request())])
    names = [n for n, _ in events]
    assert names[-1] == "done"
    assert any(n == "text-delta" for n, _ in events)
    text = "".join(d.get("delta", "") for n, d in events if n == "text-delta")
    assert text == "Hello there"
    assert any(n == "usage" for n, _ in events)


@respx.mock
async def test_tool_call_turn_emits_tool_events() -> None:
    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )

    def call_model(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("list_networks", {})])
        return ModelResponse(parts=[TextPart("You have one network.")])

    with agent.override(model=FunctionModel(call_model)):
        events = _parse([e async for e in turn_events(_request())])

    names = [n for n, _ in events]
    assert "tool-call" in names
    assert "tool-result" in names
    tool_call = next(d for n, d in events if n == "tool-call")
    assert tool_call["name"] == "list_networks"


@respx.mock
async def test_save_report_emits_report_created() -> None:
    respx.post("http://app:8000/api/v1/agent/reports").mock(
        return_value=httpx.Response(
            201,
            json={"report_id": "8a3a2e6e-0000-0000-0000-000000000000", "name": "R"},
        )
    )

    def call_model(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[ToolCallPart("save_report", {"name": "R", "markdown": "## A\nx"})]
            )
        return ModelResponse(parts=[TextPart("Saved.")])

    with agent.override(model=FunctionModel(call_model)):
        events = _parse([e async for e in turn_events(_request())])

    created = next(d for n, d in events if n == "report-created")
    assert created["name"] == "R"


async def test_provider_error_becomes_error_event() -> None:
    def boom(messages, info: AgentInfo) -> ModelResponse:
        msg = "rate limited"
        raise RuntimeError(msg)

    with agent.override(model=FunctionModel(boom)):
        events = _parse([e async for e in turn_events(_request())])
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)
```

If `ToolCallPart`'s constructor signature differs in the installed version (args as JSON string vs dict), follow the installed signature. Same for `TestModel(call_tools=[], custom_output_text=...)`.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_service_loop.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Write tools and loop**

`src/agent/tools.py`:

```python
"""The assistant agent and its tools. Tools call the pypsa-app API only."""

from dataclasses import dataclass
from typing import Any

import httpx
from pydantic_ai import Agent, RunContext

INSTRUCTIONS = """\
You are the PyPSA App assistant. You help users understand their energy system
networks and write reports about them.

You can list the user's networks and save markdown reports into the app.
Reports use `## ` headings for sections. Do not include a `# ` title line,
the report name is passed separately. When the user asks for a report or a
written summary, save it with save_report and tell them where to find it.
Keep chat answers concise.
"""


@dataclass
class TurnDeps:
    app_base_url: str
    turn_token: str
    http: httpx.AsyncClient


def _headers(deps: TurnDeps) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {deps.turn_token}",
        "Accept": "application/json",
    }


agent: Agent[TurnDeps, str] = Agent(deps_type=TurnDeps, instructions=INSTRUCTIONS)


@agent.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the user's energy system networks with their ids and names."""
    response = await ctx.deps.http.get(
        f"{ctx.deps.app_base_url}/api/v1/agent/networks", headers=_headers(ctx.deps)
    )
    response.raise_for_status()
    return response.json()


@agent.tool
async def save_report(ctx: RunContext[TurnDeps], name: str, markdown: str) -> dict[str, Any]:
    """Save a markdown report into the app. Returns the created report reference."""
    response = await ctx.deps.http.post(
        f"{ctx.deps.app_base_url}/api/v1/agent/reports",
        headers=_headers(ctx.deps),
        json={"name": name, "markdown": markdown},
    )
    response.raise_for_status()
    return response.json()
```

`src/agent/loop.py`:

```python
"""Translate one PydanticAI run into the SSE event protocol."""

import json
import logging
from collections.abc import AsyncIterator

import httpx
from pydantic_ai import Agent
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    UserPromptPart,
)

from agent.llm import build_model
from agent.schemas import ChatMessage, TurnRequest
from agent.tools import TurnDeps, agent

logger = logging.getLogger(__name__)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _to_history(messages: list[ChatMessage]) -> list[ModelMessage]:
    history: list[ModelMessage] = []
    for message in messages[:-1]:
        if message.role == "user":
            history.append(ModelRequest(parts=[UserPromptPart(content=message.content)]))
        else:
            history.append(ModelResponse(parts=[TextPart(content=message.content)]))
    return history


def _summarize(content: object) -> str:
    text = json.dumps(content, default=str) if not isinstance(content, str) else content
    return text[:200]


async def turn_events(request: TurnRequest) -> AsyncIterator[str]:
    model = build_model(request.model)
    prompt = request.messages[-1].content
    history = _to_history(request.messages)

    async with httpx.AsyncClient(timeout=30.0) as http:
        deps = TurnDeps(
            app_base_url=request.app.base_url.rstrip("/"),
            turn_token=request.app.turn_token,
            http=http,
        )
        try:
            with agent.override(model=model):
                async with agent.iter(prompt, deps=deps, message_history=history) as run:
                    async for node in run:
                        if Agent.is_model_request_node(node):
                            async with node.stream(run.ctx) as stream:
                                async for event in stream:
                                    if isinstance(event, PartStartEvent) and isinstance(
                                        event.part, TextPart
                                    ):
                                        yield _sse("text-delta", {"delta": event.part.content})
                                    elif isinstance(event, PartDeltaEvent) and isinstance(
                                        event.delta, TextPartDelta
                                    ):
                                        yield _sse(
                                            "text-delta",
                                            {"delta": event.delta.content_delta},
                                        )
                        elif Agent.is_call_tools_node(node):
                            async with node.stream(run.ctx) as stream:
                                async for event in stream:
                                    if isinstance(event, FunctionToolCallEvent):
                                        yield _sse(
                                            "tool-call",
                                            {
                                                "id": event.part.tool_call_id,
                                                "name": event.part.tool_name,
                                                "args": event.part.args_as_dict(),
                                            },
                                        )
                                    elif isinstance(event, FunctionToolResultEvent):
                                        result = event.result
                                        yield _sse(
                                            "tool-result",
                                            {
                                                "id": result.tool_call_id,
                                                "name": result.tool_name,
                                                "summary": _summarize(result.content),
                                            },
                                        )
                                        if (
                                            result.tool_name == "save_report"
                                            and isinstance(result.content, dict)
                                            and "report_id" in result.content
                                        ):
                                            yield _sse(
                                                "report-created",
                                                {
                                                    "report_id": result.content["report_id"],
                                                    "name": result.content.get("name", ""),
                                                },
                                            )
                usage = run.usage()
                yield _sse(
                    "usage",
                    {
                        "input_tokens": usage.input_tokens,
                        "output_tokens": usage.output_tokens,
                    },
                )
        except Exception as e:
            logger.exception("Turn failed")
            yield _sse("error", {"kind": "provider", "message": str(e)[:500]})
        yield _sse("done", {})
```

Notes for the implementer:
- Import paths for the event classes may be `pydantic_ai` top level instead of `pydantic_ai.messages` depending on the installed version. Use the Step 2 verification approach from Task 10 (`python -c "import ..."`) to pin them down.
- `run.usage()` may be a property (`run.usage`). Check with `inspect`.
- `FunctionToolResultEvent.result` is a `ToolReturnPart` carrying `tool_call_id`, `tool_name`, `content`. If attribute names differ, print one event under `FunctionModel` and adjust.
- If `PartStartEvent` for text does not occur separately from deltas in the installed version, the `text-delta` from deltas alone is fine. Keep the PartStartEvent branch only if the first text chunk otherwise goes missing (TestModel emits it this way).

`src/agent/main.py` becomes:

```python
"""Agent service FastAPI app."""

from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from agent.loop import turn_events
from agent.schemas import TurnRequest

app = FastAPI(title="pypsa-app agent service")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/turns")
def post_turn(request: TurnRequest) -> StreamingResponse:
    """Run one turn. The SSE stream is the turn."""
    return StreamingResponse(turn_events(request), media_type="text/event-stream")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_service_loop.py -v`
Expected: PASS

- [ ] **Step 5: Run the whole Python suite**

Run: `uv run pytest`
Expected: PASS

- [ ] **Step 6: Lint and commit**

```bash
uv run ruff check src/ tests/ && uv run ruff format src/ tests/
git add src/agent/ tests/test_agent_service_loop.py
git commit -m "feat(agent): pydantic-ai loop with list_networks and save_report tools"
```

---

### Task 12: Compose, Dockerfile, env, and generated docs

**Files:**
- Modify: `Dockerfile` (line 30: `uv sync --frozen --extra full --no-dev` gains `--extra agent`)
- Modify: `compose/compose.services.yaml` (new `agent` service)
- Modify: `compose/.env.local` (agent settings for dev)
- Regenerate: `docs/configuration.md`, `compose/.env.example`

**Interfaces:**
- Consumes: settings names from Task 1, the `agent.main:app` entrypoint from Task 11.

- [ ] **Step 1: Dockerfile**

Change line 30's sync to:

```dockerfile
    fi && uv sync --frozen --extra full --extra agent --no-dev
```

- [ ] **Step 2: Compose service**

Append to `compose/compose.services.yaml` services (mirroring the snakedispatch published-port pattern so the host-run dev API reaches it):

```yaml
  # Assistant backend. The port is published so the host-run dev API reaches it,
  # matching the snakedispatch pattern.
  agent:
    build:
      context: ..
      dockerfile: Dockerfile
      target: backend
    container_name: pypsa-app-agent
    env_file: .env.local
    command: ["watchfiles", "--filter", "python", "uvicorn agent.main:app --host 0.0.0.0 --port 8000", "/app/src"]
    ports:
    - "${AGENT_PORT:-8020}:8000"
    volumes:
    - ../src:/app/src
    healthcheck:
      test: ["CMD-SHELL", "python -c 'import urllib.request; urllib.request.urlopen(\"http://localhost:8000/health\")'"]
      interval: 10s
      timeout: 5s
      retries: 5
```

- [ ] **Step 3: Dev env values**

Append to `compose/.env.local`:

```bash
# Agent (assistant chat)
AGENT_SERVICE_URL=http://localhost:8020
AGENT_SERVICE_SECRET=dev-agent-secret-not-for-production
AGENT_LLM_PROVIDER=anthropic
AGENT_LLM_MODEL=claude-sonnet-4-5
AGENT_LLM_API_KEY=
```

`AGENT_LLM_API_KEY` stays empty in the tracked file. Developers put a real key in their untracked `.env`.

- [ ] **Step 4: Regenerate settings docs**

Run: `uv run python scripts/generate_settings_docs.py`
Expected: `docs/configuration.md` and `compose/.env.example` gain the Agent category. Inspect the diff.

- [ ] **Step 5: Build and smoke test**

```bash
docker compose -f compose/compose.services.yaml --env-file compose/.env.local build agent
docker compose -f compose/compose.services.yaml --env-file compose/.env.local up -d agent
curl -fsS http://localhost:8020/health
docker compose -f compose/compose.services.yaml --env-file compose/.env.local down
```

Expected: `{"status":"ok"}`

- [ ] **Step 6: Commit**

```bash
git add Dockerfile compose/compose.services.yaml compose/.env.local compose/.env.example docs/configuration.md
git commit -m "feat(compose): agent service container"
```

---

### Task 13: OpenAPI regeneration and frontend type aliases

**Files:**
- Regenerate: `frontend/app/src/lib/api/schema.d.ts`
- Modify: `frontend/app/src/lib/api/client.ts`

**Interfaces:**
- Produces frontend types: `AgentSessionResponse`, `AgentMessageResponse`, `AgentMessageParts`, `TurnStartedResponse` re-exported from `client.ts`.

- [ ] **Step 1: Regenerate the schema**

The generator reads a running server. The agent router must be mounted, so start the dev server with agent settings:

```bash
AGENT_SERVICE_URL=http://localhost:8020 AGENT_SERVICE_SECRET=dev uv run pypsa-app serve &
sleep 3
cd frontend/app && npm run gen:api
kill %1
```

Expected: `schema.d.ts` gains `/api/v1/agent/...` paths and the new schemas, plus `agent_enabled` on `VersionResponse`.

- [ ] **Step 2: Add type aliases**

In `frontend/app/src/lib/api/client.ts`, next to the existing aliases:

```ts
export type AgentSessionResponse = Schemas["AgentSessionResponse"]
export type AgentMessageResponse = Schemas["AgentMessageResponse"]
export type AgentMessageParts = Schemas["AgentMessageParts"]
export type TurnStartedResponse = Schemas["TurnStartedResponse"]
```

- [ ] **Step 3: Check and commit**

```bash
cd frontend/app && npm run check && npm run lint
git add frontend/app/src/lib/api/schema.d.ts frontend/app/src/lib/api/client.ts
git commit -m "feat(frontend): generated agent API types"
```

---

### Task 14: Markdown renderer gains headings and fenced code

**Files:**
- Modify: `frontend/app/src/features/reports/markdown.tsx`
- Test: `frontend/app/src/features/reports/markdown.test.tsx` (extend)

**Interfaces:**
- Produces: `renderMarkdown(text)` additionally renders `### `/`## `/`# ` lines as headings (h3/h4 elements, small) and triple-backtick fences as `<pre><code>` blocks. Chat answers and report text both use it.

- [ ] **Step 1: Write the failing tests**

Append to `markdown.test.tsx`, following its existing render helpers:

```tsx
it("renders headings", () => {
  render(<div>{renderMarkdown("## Findings\ntext")}</div>)
  expect(screen.getByText("Findings").tagName).toMatch(/H[34]/)
})

it("renders fenced code blocks verbatim", () => {
  render(<div>{renderMarkdown("```\nconst a = 1\n**not bold**\n```")}</div>)
  const pre = screen.getByText(/const a = 1/)
  expect(pre.closest("pre")).not.toBeNull()
  expect(screen.getByText(/\*\*not bold\*\*/)).toBeTruthy()
})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd frontend/app && npx vitest run src/features/reports/markdown.test.tsx`
Expected: FAIL

- [ ] **Step 3: Extend the renderer**

In `markdown.tsx`, inside the line loop that currently detects `- ` bullets and paragraphs, add before paragraph handling:

- Fence state: a line strictly starting with ```` ``` ```` toggles a code buffer. While buffering, push raw lines. On close, emit:

```tsx
<pre key={key} className="overflow-x-auto rounded-md border bg-surface-low p-3 text-xs">
  <code>{codeLines.join("\n")}</code>
</pre>
```

- Headings: lines starting with `# `, `## `, or `### ` emit:

```tsx
<h3 key={key} className="mt-4 text-sm font-semibold tracking-tight">{inline(text)}</h3>
```

using the existing inline pass for the heading text and mapping `#`/`##` to `h3`, `###` to `h4`. Keep the closed-subset philosophy of the file, no HTML emission.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd frontend/app && npx vitest run src/features/reports/markdown.test.tsx`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add frontend/app/src/features/reports/markdown.tsx frontend/app/src/features/reports/markdown.test.tsx
git commit -m "feat(frontend): markdown headings and fenced code blocks"
```

---

### Task 15: Agent query hooks, auth flag, and turn stream hook

**Files:**
- Modify: `frontend/app/src/stores/auth.tsx` (add `agentEnabled` to `AuthState` and the provider value)
- Modify: `frontend/app/src/lib/api/queries.ts`
- Create: `frontend/app/src/lib/api/agent-stream.ts`
- Test: `frontend/app/src/lib/api/agent-stream.test.tsx`, extend `queries.mutations.test.tsx` style in a new `frontend/app/src/lib/api/agent-queries.test.tsx`

**Interfaces:**
- Produces:
  - `useAuth().agentEnabled: boolean` (from `version.agent_enabled`)
  - `useAgentSessions(enabled?)`, `useAgentMessages(sessionId | undefined)`, `useCreateAgentSession()` (navigates to `/assistant/{id}`), `useDeleteAgentSession()`, `useSendAgentMessage(sessionId)` returning `TurnStartedResponse`
  - `useAgentTurn(sessionId: string | null, messageId: string | null)` returning `{ text, tools, reports, status, error }` with `status: "idle" | "streaming" | "done" | "error"`, `tools: {id, name, summary}[]`, `reports: {report_id, name}[]`

- [ ] **Step 1: Auth flag**

In `stores/auth.tsx`, add `agentEnabled: boolean` to the `AuthState` interface and `agentEnabled: version?.agent_enabled ?? false,` to the `value` object next to `runsEnabled`.

- [ ] **Step 2: Query hooks**

Append to `queries.ts`, following the file's conventions (`unwrap`, `showApiError`, invalidations):

```ts
export function useAgentSessions(enabled = true) {
  return useQuery({
    queryKey: ["agent-sessions"],
    queryFn: async () => unwrap(await api.GET("/api/v1/agent/sessions/", {})),
    enabled,
    staleTime: 5000,
  })
}

export function useAgentMessages(sessionId: string | undefined) {
  return useQuery({
    queryKey: ["agent-messages", sessionId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId! } },
        }),
      ),
    enabled: !!sessionId,
    staleTime: 5000,
  })
}

export function useCreateAgentSession() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (name?: string) =>
      unwrap(await api.POST("/api/v1/agent/sessions/", { body: { name: name ?? "New session" } })),
    onSuccess: (session) => {
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
      navigate(`/assistant/${session.id}`)
    },
    onError: showApiError,
  })
}

export function useDeleteAgentSession() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: id } },
        }),
      ),
    onSuccess: (_data, id) => {
      qc.removeQueries({ queryKey: ["agent-messages", id] })
      qc.invalidateQueries({ queryKey: ["agent-sessions"] })
    },
    onError: showApiError,
  })
}

export function useSendAgentMessage(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (content: string) =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId } },
          body: { content },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["agent-messages", sessionId] })
    },
    onError: showApiError,
  })
}
```

- [ ] **Step 3: Write the failing stream hook test**

`agent-stream.test.tsx`, mocking `EventSource` the way `sse.test.tsx` does (look there first and reuse its mock class):

```tsx
import { act, renderHook } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { useAgentTurn } from "./agent-stream"

// Reuse the EventSource mock pattern from sse.test.tsx (a class capturing
// instances with emit helpers for named events).

describe("useAgentTurn", () => {
  it("accumulates text deltas and tool calls, finishes on done", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"))
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "Hel" }) // codespell:ignore hel
      source.emit("text-delta", { delta: "lo" })
      source.emit("tool-call", { id: "t1", name: "list_networks", args: {} })
      source.emit("tool-result", { id: "t1", name: "list_networks", summary: "2" })
      vi.advanceTimersByTime(200)
    })
    expect(result.current.text).toBe("Hello")
    expect(result.current.tools).toEqual([{ id: "t1", name: "list_networks", summary: "2" }])

    act(() => source.emit("done", {}))
    expect(result.current.status).toBe("done")
  })

  it("resets accumulated state on reconnect open", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"))
    const source = MockEventSource.last()
    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "abc" })
      vi.advanceTimersByTime(200)
    })
    act(() => {
      source.emitOpen()
      vi.advanceTimersByTime(200)
    })
    expect(result.current.text).toBe("")
  })
})
```

- [ ] **Step 4: Run test to verify it fails**

Run: `cd frontend/app && npx vitest run src/lib/api/agent-stream.test.tsx`
Expected: FAIL (module missing)

- [ ] **Step 5: Write the hook**

`frontend/app/src/lib/api/agent-stream.ts`:

```ts
/** Typed SSE stream of one agent turn.
 *
 * The server replays the whole turn buffer on every connect, so accumulated
 * state resets on open. That makes native EventSource reconnects safe.
 */
import { useEffect, useRef, useState } from "react"

export type AgentTurnStatus = "idle" | "streaming" | "done" | "error"

export interface AgentToolCall {
  id: string
  name: string
  summary?: string
}

export interface AgentReportRef {
  report_id: string
  name: string
}

export function useAgentTurn(sessionId: string | null, messageId: string | null) {
  const [text, setText] = useState("")
  const [tools, setTools] = useState<AgentToolCall[]>([])
  const [reports, setReports] = useState<AgentReportRef[]>([])
  const [status, setStatus] = useState<AgentTurnStatus>("idle")
  const [error, setError] = useState<string | null>(null)
  const textRef = useRef("")

  useEffect(() => {
    if (!sessionId || !messageId) {
      setStatus("idle")
      return
    }
    textRef.current = ""
    setText("")
    setTools([])
    setReports([])
    setError(null)
    setStatus("streaming")

    const source = new EventSource(
      `/api/v1/agent/sessions/${sessionId}/events?message=${messageId}`,
      { withCredentials: true },
    )
    let dirty = false
    const flushTimer = setInterval(() => {
      if (!dirty) return
      dirty = false
      setText(textRef.current)
    }, 100)

    source.onopen = () => {
      // Full replay follows, drop anything from the previous connection.
      textRef.current = ""
      setText("")
      setTools([])
      setReports([])
    }
    source.addEventListener("text-delta", (e) => {
      textRef.current += (JSON.parse(e.data) as { delta: string }).delta
      dirty = true
    })
    source.addEventListener("tool-call", (e) => {
      const data = JSON.parse(e.data) as AgentToolCall
      setTools((prev) => [...prev, { id: data.id, name: data.name }])
    })
    source.addEventListener("tool-result", (e) => {
      const data = JSON.parse(e.data) as AgentToolCall
      setTools((prev) => prev.map((t) => (t.id === data.id ? { ...t, summary: data.summary } : t)))
    })
    source.addEventListener("report-created", (e) => {
      setReports((prev) => [...prev, JSON.parse(e.data) as AgentReportRef])
    })
    source.addEventListener("error", (e: MessageEvent) => {
      if (e.data) setError((JSON.parse(e.data) as { message: string }).message)
    })
    source.addEventListener("done", () => {
      setText(textRef.current)
      setStatus((s) => (s === "streaming" ? "done" : s))
      source.close()
    })
    source.onerror = () => {
      // Native reconnect handles transient drops, the replay makes it safe.
    }

    return () => {
      clearInterval(flushTimer)
      source.close()
    }
  }, [sessionId, messageId])

  return { text, tools, reports, status, error }
}
```

Note the SSE `error` *named event* from the server and the transport-level `onerror` are different channels. If the named listener clashes with the transport handler in jsdom, rename the server event in backend and here to `turn-error` (adjust Task 7, 9, 11 vocabularies consistently). Verify with the test.

- [ ] **Step 6: Run tests, check, commit**

```bash
cd frontend/app && npx vitest run src/lib/api && npm run check && npm run lint
git add src/stores/auth.tsx src/lib/api/queries.ts src/lib/api/agent-stream.ts src/lib/api/agent-stream.test.tsx
git commit -m "feat(frontend): agent session hooks and turn stream"
```

---

### Task 16: Assistant page, route, and navigation

**Files:**
- Create: `frontend/app/src/features/assistant/AssistantPage.tsx`
- Modify: `frontend/app/src/App.tsx` (lazy import + two routes)
- Modify: `frontend/app/src/components/shell/Sidebar.tsx` (nav entry)
- Modify: `frontend/app/src/components/palette/commands.ts` (navigation command gated on `agentEnabled`, extend `CommandCtx`)
- Test: `frontend/app/src/features/assistant/AssistantPage.test.tsx`

**Interfaces:**
- Consumes: hooks from Task 15, `renderMarkdown` (Task 14), `Denied` component, `useAuth().agentEnabled`.
- Produces: routes `/assistant` and `/assistant/:sessionId`. Sessions rail left, chat right. Composer disabled while a turn streams. Tool calls render as muted rows, report refs as link chips to `/reports/{id}`.

- [ ] **Step 1: Write the failing test**

```tsx
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
// Reuse the page-test harness from RunDetailPage.test.tsx: stubFetch routes for
// /api/v1/version/ (agent_enabled true), /api/v1/users/me equivalents, and the
// agent session endpoints, wrapped in MemoryRouter at /assistant.

describe("AssistantPage", () => {
  it("shows Denied when the agent is not enabled", async () => {
    // version stub with agent_enabled: false
    renderAssistant({ agentEnabled: false })
    expect(await screen.findByText(/not enabled/i)).toBeTruthy()
  })

  it("lists sessions and shows the empty chat state", async () => {
    // stubs: sessions list -> [{id: "s1", name: "chat", ...}]
    renderAssistant({ agentEnabled: true })
    expect(await screen.findByText("chat")).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
  })
})
```

Follow `RunDetailPage.test.tsx` verbatim for the harness helpers (`stubFetch`, `testQueryClient`, `wrapper`).

- [ ] **Step 2: Run test to verify it fails**

Run: `cd frontend/app && npx vitest run src/features/assistant`
Expected: FAIL (module missing)

- [ ] **Step 3: Write the page**

`frontend/app/src/features/assistant/AssistantPage.tsx`:

```tsx
import { MessageSquarePlus, Send, Sparkles, Trash2 } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { useNavigate, useParams } from "react-router"
import { Denied } from "@/components/Denied"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { renderMarkdown } from "@/features/reports/markdown"
import type { AgentMessageResponse } from "@/lib/api/client"
import { useAgentTurn } from "@/lib/api/agent-stream"
import {
  useAgentMessages,
  useAgentSessions,
  useCreateAgentSession,
  useDeleteAgentSession,
  useSendAgentMessage,
} from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { cn } from "@/lib/utils"

/** The assistant chat. Sessions on the left rail, one conversation on the right. */
export default function AssistantPage() {
  const { agentEnabled, mode } = useAuth()
  const { sessionId } = useParams()

  if (mode === "loading") return null
  if (!agentEnabled) return <Denied>The assistant is not enabled on this server.</Denied>

  return (
    <div className="flex h-full">
      <SessionRail activeId={sessionId} />
      {sessionId ? (
        <ChatPane key={sessionId} sessionId={sessionId} />
      ) : (
        <EmptyState />
      )}
    </div>
  )
}

function SessionRail({ activeId }: { activeId?: string }) {
  const navigate = useNavigate()
  const { data: sessions } = useAgentSessions()
  const createSession = useCreateAgentSession()
  const deleteSession = useDeleteAgentSession()

  return (
    <div className="flex w-64 shrink-0 flex-col border-r bg-sidebar">
      <div className="flex items-center justify-between border-b px-3 py-2.5">
        <span className="text-[13px] font-semibold">Assistant</span>
        <Button
          variant="ghost"
          size="icon"
          className="size-7"
          onClick={() => createSession.mutate(undefined)}
          disabled={createSession.isPending}
        >
          <MessageSquarePlus className="size-4" />
        </Button>
      </div>
      <div className="flex-1 overflow-y-auto p-1">
        {(sessions ?? []).map((s) => (
          <div
            key={s.id}
            className={cn(
              "group flex h-8 cursor-pointer items-center gap-2 rounded-md px-2 text-[13px] hover:bg-list-item-hover",
              s.id === activeId && "bg-list-item-hover",
            )}
            onClick={() => navigate(`/assistant/${s.id}`)}
          >
            <span className="min-w-0 flex-1 truncate">{s.name}</span>
            <Button
              variant="ghost"
              size="icon"
              className="size-6 opacity-0 group-hover:opacity-100"
              onClick={(e) => {
                e.stopPropagation()
                deleteSession.mutate(s.id)
                if (s.id === activeId) navigate("/assistant")
              }}
            >
              <Trash2 className="size-3.5" />
            </Button>
          </div>
        ))}
      </div>
    </div>
  )
}

function EmptyState() {
  const createSession = useCreateAgentSession()
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 text-muted-foreground">
      <Sparkles className="size-8" />
      <p className="text-sm">Ask about your networks, or have a report written.</p>
      <Button onClick={() => createSession.mutate(undefined)}>New session</Button>
    </div>
  )
}

function ChatPane({ sessionId }: { sessionId: string }) {
  const { data: messages, refetch } = useAgentMessages(sessionId)
  const send = useSendAgentMessage(sessionId)
  const [liveMessageId, setLiveMessageId] = useState<string | null>(null)
  const turn = useAgentTurn(sessionId, liveMessageId)
  const [input, setInput] = useState("")
  const bottomRef = useRef<HTMLDivElement>(null)

  // A streaming message may already exist after a reload, resume its stream.
  useEffect(() => {
    const streaming = messages?.find((m) => m.status === "streaming")
    if (streaming && !liveMessageId) setLiveMessageId(streaming.id)
  }, [messages, liveMessageId])

  useEffect(() => {
    if (turn.status === "done" || turn.status === "error") {
      refetch().then(() => setLiveMessageId(null))
    }
  }, [turn.status, refetch])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" })
  }, [messages, turn.text])

  const busy = send.isPending || turn.status === "streaming"

  const submit = () => {
    const content = input.trim()
    if (!content || busy) return
    setInput("")
    send.mutate(content, { onSuccess: (r) => setLiveMessageId(r.message_id) })
  }

  return (
    <div className="flex min-w-0 flex-1 flex-col">
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-3xl flex-col gap-3 px-6 py-6">
          {(messages ?? [])
            .filter((m) => m.id !== liveMessageId)
            .map((m) => (
              <MessageBubble key={m.id} message={m} />
            ))}
          {liveMessageId && <LiveBubble turn={turn} />}
          <div ref={bottomRef} />
        </div>
      </div>
      <div className="border-t p-3">
        <div className="mx-auto flex max-w-3xl items-end gap-2">
          <Textarea
            rows={1}
            placeholder="Ask about your networks…"
            className="max-h-32 min-h-9 resize-none"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault()
                submit()
              }
            }}
          />
          <Button size="icon" className="size-9 shrink-0" onClick={submit} disabled={busy}>
            {busy ? <Spinner className="size-4" /> : <Send className="size-4" />}
          </Button>
        </div>
      </div>
    </div>
  )
}

function ToolRow({ name, summary }: { name: string; summary?: string }) {
  return (
    <div className="rounded-md border bg-surface-low px-2 py-1 text-xs text-muted-foreground">
      ran <span className="font-mono">{name}</span>
      {summary ? <span className="opacity-70"> · {summary}</span> : null}
    </div>
  )
}

function ReportChip({ reportId, name }: { reportId: string; name: string }) {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      className="w-fit rounded-md border bg-card px-2 py-1 text-xs hover:bg-list-item-hover"
      onClick={() => navigate(`/reports/${reportId}`)}
    >
      Report created: <span className="font-medium">{name}</span>
    </button>
  )
}

function MessageBubble({ message }: { message: AgentMessageResponse }) {
  if (message.role === "user") {
    const text = message.parts.parts
      .filter((p) => p.type === "text")
      .map((p) => p.text)
      .join("")
    return (
      <div className="max-w-[85%] self-end whitespace-pre-wrap rounded-lg bg-primary px-3 py-2 text-sm text-primary-foreground">
        {text}
      </div>
    )
  }
  return (
    <div className="flex max-w-[85%] flex-col gap-2 self-start">
      {message.parts.parts.map((part, i) => {
        if (part.type === "text")
          return (
            <div key={i} className="space-y-3 rounded-lg border bg-card px-3 py-2 text-sm leading-relaxed">
              {renderMarkdown(part.text)}
            </div>
          )
        if (part.type === "tool-call") return <ToolRow key={i} name={part.name} summary={part.summary} />
        return <ReportChip key={i} reportId={part.report_id} name={part.name} />
      })}
      {message.status === "error" && (
        <div className="rounded-md border border-destructive/40 px-2 py-1 text-xs text-destructive">
          This turn failed. Send a new message to retry.
        </div>
      )}
    </div>
  )
}

function LiveBubble({ turn }: { turn: ReturnType<typeof useAgentTurn> }) {
  return (
    <div className="flex max-w-[85%] flex-col gap-2 self-start">
      {turn.tools.map((t) => (
        <ToolRow key={t.id} name={t.name} summary={t.summary} />
      ))}
      {turn.reports.map((r) => (
        <ReportChip key={r.report_id} reportId={r.report_id} name={r.name} />
      ))}
      <div className="space-y-3 rounded-lg border bg-card px-3 py-2 text-sm leading-relaxed">
        {turn.text ? renderMarkdown(turn.text) : <Spinner className="size-4" />}
      </div>
      {turn.error && (
        <div className="rounded-md border border-destructive/40 px-2 py-1 text-xs text-destructive">
          {turn.error}
        </div>
      )}
    </div>
  )
}
```

Check the actual export shape of `Denied` and `Spinner` before using (named vs default). Adjust part-type narrowing if the generated union needs explicit type guards for TypeScript.

- [ ] **Step 4: Wire route, sidebar, palette**

In `App.tsx`:

```tsx
const AssistantPage = lazy(() => import("@/features/assistant/AssistantPage"))
```

and inside the `RootLayout` route group, after the reports routes:

```tsx
<Route path="assistant" element={<AssistantPage />} />
<Route path="assistant/:sessionId" element={<AssistantPage />} />
```

In `Sidebar.tsx`, import `Sparkles` from lucide and add after the Reports item, gated like runs:

```tsx
{agentEnabled && (
  <NavItem to="/assistant" icon={Sparkles} label="Assistant" collapsed={collapsed} />
)}
```

with `agentEnabled` taken from the same `useAuth()` call that provides `runsEnabled`.

In `commands.ts`, add `agentEnabled?: boolean` to `CommandCtx` (wire it where `runsEnabled` is passed in) and:

```ts
{
  id: "nav.assistant",
  label: "Assistant",
  group: "Navigation",
  icon: Sparkles,
  enabled: (c) => !!c.agentEnabled,
  run: (c) => c.navigate("/assistant"),
},
```

Add one gating assertion to `commands.test.ts` mirroring the runs command test.

- [ ] **Step 5: Run tests and the full frontend gate**

```bash
cd frontend/app && npx vitest run && npm run check && npm run lint
```

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add frontend/app/src/features/assistant/AssistantPage.tsx frontend/app/src/features/assistant/AssistantPage.test.tsx frontend/app/src/App.tsx frontend/app/src/components/shell/Sidebar.tsx frontend/app/src/components/palette/commands.ts frontend/app/src/components/palette/commands.test.ts
git commit -m "feat(frontend): assistant chat page"
```

---

### Task 17: End-to-end smoke and full gates

**Files:**
- None new. Verification only.

- [ ] **Step 1: Full Python suite and lint**

```bash
uv run pytest
uv run ruff check src/ tests/
```

Expected: PASS

- [ ] **Step 2: Full frontend gate**

```bash
cd frontend/app && npm run build
```

Expected: PASS (tsc, vitest, vite build)

- [ ] **Step 3: Manual end-to-end with a real key**

Put a real `AGENT_LLM_API_KEY` in the untracked `.env`, then:

```bash
docker compose -f compose/compose.services.yaml --env-file compose/.env.local up -d agent
AGENT_SERVICE_URL=http://localhost:8020 AGENT_SERVICE_SECRET=dev-agent-secret-not-for-production uv run pypsa-app serve
```

In the app: open `/assistant`, create a session, send "List my networks, then write me a short report titled Test Report about what you found." Verify streamed text, a tool row, a report chip, and the report under `/reports`. Reload mid-turn and confirm the stream resumes. Close the tab mid-turn, reopen, confirm the finished message is persisted.

- [ ] **Step 4: Pre-commit over everything**

```bash
pre-commit run --all-files
```

Fix whatever it flags and commit as `chore: pre-commit fixes` if needed.

- [ ] **Step 5: Final commit if anything is pending**

```bash
git status
```

Expected: clean tree, all work committed. Do not push.

---

## Self-Review Notes

- Spec coverage: settings (T1), tables (T2), parts schema (T3), turn token (T4), markdown conversion (T5), client + error handler (T6), buffer + runner (T7), back-channel (T8), sessions + SSE + cancel + version flag (T9), service scaffold (T10), loop + tools + /turns (T11), compose (T12), types (T13), markdown rendering (T14), hooks + stream (T15), page + nav (T16), gates (T17).
- Known verification points called out inline: PydanticAI import paths and event attribute names (T10 step 2, T11 notes), `Network` column names (T8), conftest fixture names (T2), SSE named event `error` vs transport error (T15).
- Out of scope by design: code execution tools, workspace dirs, snakedispatch triggering, sandboxing, per-user keys, Redis-backed buffers.
