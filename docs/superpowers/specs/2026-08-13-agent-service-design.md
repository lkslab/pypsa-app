# Agent service design

Status: approved design, 2026-08-13. Background research: `2026-08-12-agent-chat-sandbox-research.md`. Implementation plan to follow in `docs/superpowers/plans/`.

## Goal

An in-app AI assistant reachable from a dedicated chat page. Users converse with it, it answers questions about their networks, and it writes markdown reports that appear as regular app reports. Later phases add code execution against a cloned pypsa-eur workspace and snakedispatch run triggering. The minimal version builds the full structure (service, protocol, persistence, UI) with a small tool set and no sandboxing.

## Settled decisions

| Decision | Choice |
|---|---|
| Agent brain location | New sibling service, one shared container for all sessions |
| Session mental model | Session = DB rows. Turn = short-lived job. Workspace = directory (container only in the future sandbox phase) |
| Execution model | Script passing, claude.ai shape. The agent is never "inside" the sandbox. Sandboxes attach lazily to sessions later |
| Agent framework | PydanticAI over one wire protocol, OpenAI-compatible endpoints only. Config is model, api_key, base_url. Anthropic is reached through its OpenAI compatibility endpoint (default base_url), Ollama and vLLM natively. Trade-off accepted: no prompt caching through the compatibility layer |
| LLM key scope | Instance level via settings for now. Config travels per turn request, so per-user BYOK later is app-side only |
| Frontend placement | Dedicated routed page `/assistant`. The mocked workspace inspector panel stays untouched |
| App to agent protocol | OpenAI-shaped messages in, custom typed SSE events out. Not chat-completions compatible, since agent-service executes tools itself |
| Network policy | agent-service talks to exactly two things, the pypsa-app API and the LLM provider. Never to snakedispatch, which clones workflows from git anyway, so local workspace edits could not reach it through any path |
| Naming | Package `src/agent/`, compose service `agent`, settings `agent_*`, routes `/api/v1/agent`. Same Docker image as the app, second command, celery-worker style |

## System shape

```
Browser ◄─REST/SSE─► pypsa-app ◄─HTTP/SSE─► agent (sibling container)
                        │                      │ PydanticAI loop, all sessions
                        ▼                      │ workspace dirs /data/workspaces/{session_id}
                   snakedispatch ◄─────────────┘ back-channel: app REST API only
```

pypsa-app owns chat UI, auth, persistence, browser streaming, and the snakedispatch bridge. agent-service owns the loop and tool execution. It is stateless apart from workspace directories. Every turn request carries full history and model config.

## agent-service (`src/agent/`)

Small FastAPI app, run as `uvicorn agent.main:app`. Same image as the backend, new compose service.

### API

`POST /turns` with body:

```json
{
  "session_id": "uuid",
  "messages": [{"role": "user|assistant", "content": "..."}],
  "model": {"provider": "anthropic|openai|openai_compatible", "model": "...", "api_key": "...", "base_url": null},
  "app": {"base_url": "http://api:8000", "turn_token": "..."}
}
```

Response is an SSE stream. The stream is the turn. Events:

| event | data |
|---|---|
| `text-delta` | `{"delta": str}` |
| `tool-call` | `{"id": str, "name": str, "args": object}` |
| `tool-result` | `{"id": str, "name": str, "summary": str}` |
| `report-created` | `{"report_id": str, "name": str}` |
| `usage` | `{"input_tokens": int, "output_tokens": int}` |
| `error` | `{"kind": "provider|tool|internal", "message": str}` |
| `done` | `{}` |

Phase 2 adds `GET /sessions/{id}/files/{path}` for harvesting workspace artifacts.

### Loop

One module-level PydanticAI `Agent` with the tool set. Per turn, model config from the request builds the model object. The turn handler iterates PydanticAI's streamed run and translates its steps into the SSE events above. PydanticAI internally runs the tool-use cycle: model proposes a tool call, arguments are validated against the function signature, the function runs, the result goes back to the model, repeat until final text.

### Tools

- Phase 1: `list_networks`, `save_report(name, markdown)`. Both call the app REST API with the turn token.
- Phase 2: `run_python(code)`, `run_shell(command)` with cwd `/data/workspaces/{session_id}/`, `clone_workflow(repo_url)`. Execution inside the agent container, no sandboxing yet by explicit decision.
- Phase 3: `submit_run(...)`, `get_run_status(run_id)` via the app API.

### Back-channel auth

The app mints a short-lived HMAC token per turn (turn id, user id, expiry, signed with shared secret `agent_service_secret`). agent-service echoes it as a bearer token on app API calls. The app validates the signature and authorizes as the embedded user through the normal permission ladder. No long-lived credentials in the agent container.

## pypsa-app backend

### Routes (`api/routes/agent/`, sub-router package like `admin/`)

Mounted only when `settings.agent_service_url` is set, following the runs-router precedent.

- `GET/POST /api/v1/agent/sessions`, `GET/DELETE /api/v1/agent/sessions/{id}`
- `GET /api/v1/agent/sessions/{id}/messages`
- `POST /api/v1/agent/sessions/{id}/messages` starts a turn, returns `{message_id}` immediately
- `GET /api/v1/agent/sessions/{id}/events` SSE for the live turn, replay then tail
- `POST /api/v1/agent/sessions/{id}/cancel`
- `POST /api/v1/agent/reports` back-channel endpoint converting markdown to `ReportContent`

### Models (Alembic `0010_agent_tables`)

Follows `Report` conventions: UUID PKs, owner FK CASCADE, naive UTC timestamps.

- `agent_sessions`: id, user_id, name, created_at, updated_at
- `agent_messages`: id, session_id FK, role, `parts` JSON, status (`complete|streaming|error|cancelled`), input_tokens, output_tokens, created_at

`parts` is validated at the API boundary by a versioned discriminated union (`TextPart`, `ToolCallPart` with name/args/summary, `ReportRefPart`), stored opaque, mirroring `ReportContent`.

### Turn runner

Posting a message spawns a background asyncio task in the API process. It opens the streaming request to agent-service, appends every event to an in-memory per-turn buffer, and persists the assistant message when the stream ends. The browser SSE endpoint replays the buffer from the start then tails it. Page reloads mid-turn reconnect cleanly. A closed tab does not kill the turn. The buffer sits behind a small interface so Redis Streams can replace it for multi-process full mode later, mirroring the `tasks/queue.py` protocol trick. Streaming uses the eager-status-check pattern from the runs log proxy.

### Report conversion

`POST /api/v1/agent/reports` takes `{name, markdown, network_ids?}`, splits on `## ` headings into `Section`s of `TextBlock`s, validates as `ReportContent`, creates the report owned by the turn's user. Chart and KPI fences can come later since the schema already supports them.

### Settings

New `"Agent"` category: `agent_service_url`, `agent_service_secret`, `agent_llm_provider`, `agent_llm_model`, `agent_llm_api_key`, `agent_llm_base_url`, `agent_turn_timeout`. Regenerate `docs/configuration.md` and `compose/.env.example` via `scripts/generate_settings_docs.py`.

## Frontend

- New routed page `/assistant`: sessions list left, chat right. Nav sidebar entry using the shared unavailable-state pattern when the agent is not configured. Availability signal: the version endpoint response gains an `agent_enabled` boolean.
- Components in `features/assistant/` next to the untouched mocked panel: message list with streaming markdown, composer, collapsed tool-call rows, report chip linking to `/reports/{id}`, error bubble with retry.
- A small typed-event SSE hook parsing the event protocol (the existing `useEventSource` is log-shaped). TanStack Query for sessions and history, mutation to post messages.
- No new UI kit for v1, shadcn primitives only. assistant-ui is the researched upgrade path if chat UX grows.

## Compose

New `agent` service in `compose/compose.services.yaml`: same image, `command: uvicorn agent.main:app --host 0.0.0.0`, env for LLM config + secret + `APP_BASE_URL`, volume `../data/agent:/data`, internal network, no host port. App gets `AGENT_SERVICE_URL=http://agent:8000`.

## Error handling

- `AgentServiceError` mirroring `SnakedispatchError`: unreachable 503, timeout 504, upstream 502, translated centrally in `main.py`.
- Provider errors (bad key, rate limit, context overflow) arrive as `error` events with `kind: provider` and render as readable chat errors, not 500s.
- A failed or cancelled turn persists the partial assistant message with matching status.
- Turn wall-clock timeout from settings enforced by the turn runner.

## Testing

- Markdown to `ReportContent` converter: pure unit tests.
- Turn runner: respx-mocked agent-service stream covering happy path, mid-stream disconnect, error event, timeout.
- agent-service loop: PydanticAI `TestModel`/`FunctionModel`, no real LLM calls, asserting tool dispatch and SSE event translation.
- Back-channel token: sign/verify/expiry unit tests.
- Routes: CRUD auth and 404-not-403 behavior matching existing route tests, SSE replay-then-tail.
- Frontend: `npm run check`, lint, vitest on the event hook and chat state.

## Phasing

1. **Minimal version (this design's implementation plan)**: service, protocol, persistence, `/assistant` page, tools `list_networks` + `save_report`. Chat works end to end, reports land in the app.
2. Workspace dirs, `run_python`/`run_shell`/`clone_workflow`, file and plot artifacts in chat.
3. Snakedispatch triggering through the app, run status tool.
4. End product, designed for but out of scope: per-session gVisor sandboxes replacing in-container exec, per-user BYOK, Redis Stream relay, checkpoint/restore, egress allowlist hardening. See the research doc.

## Step zero

`sandboxes` branch is behind main with no unique commits. Fast-forward it to main before implementing, since the new IA (routed pages) is the foundation for `/assistant`.
