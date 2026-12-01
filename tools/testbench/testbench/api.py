"""FastAPI app factory, the OTLP receiver and console API now, static UI later."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import httpx
import yaml
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)
from pydantic_ai.exceptions import AgentRunError
from starlette.exceptions import HTTPException as StarletteHTTPException

from testbench.acting import (
    UnknownPersonaError,
    compose_stream,
    dialog_from_messages,
    persona_instructions,
    personas,
)
from testbench.batches import BatchStore
from testbench.client import AppClient, AppError
from testbench.evals.outcome import StudySnapshot
from testbench.evals.sim import SimUser
from testbench.live import SpanBroker, live_stream_response, sse_response
from testbench.otlp import OtlpDecodeError, decode_traces
from testbench.prompt import NoModelRequest, prompt_diff, prompt_document
from testbench.proxy import session_figures, session_runs
from testbench.runner import BatchRunner, Starter, SubprocessStarter
from testbench.schemas import (
    ArtifactsView,
    ComposeRequest,
    ModelsResponse,
    NewSessionRequest,
    Persona,
    PromptDiff,
    PromptDocument,
    SessionArtifact,
    SessionFigure,
    SessionRow,
    SessionRun,
    SimReplyRequest,
    SpanDetail,
    SpanNode,
    Turn,
)
from testbench.sessions import get_session, list_sessions, parse_app_datetime
from testbench.store import SpanStore
from testbench.sweep import sweep_forever
from testbench.trigger_routes import router as trigger_router
from testbench.triggers import TriggerStore
from testbench.turns import build_tree, build_turns, span_detail

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from starlette.responses import Response as StarletteResponse
    from starlette.types import Scope

    from testbench.config import BenchConfig
    from testbench.otlp import SpanRecord

logger = logging.getLogger(__name__)

_PROTOBUF_CONTENT_TYPE = "application/x-protobuf"
_UNSUPPORTED_MEDIA_TYPE = 415
_BAD_REQUEST = 400
_NOT_FOUND = 404
_CONFLICT = 409
_UNPROCESSABLE = 422
_STATIC_DIR = Path(__file__).parent / "static"
_NO_MODEL_REQUEST_DETAIL = "turn has no model request yet"
_REF_PART_COUNT = 2
_APP_UNREACHABLE_STATUS = 502
_APP_UNREACHABLE_DETAIL = "app unreachable"
_SNAPSHOT_STAGES = ("scoping", "pre-bundle", "post-oracle")
_SIM_NOT_CONFIGURED_DETAIL = "sim not configured: set TESTBENCH_SIM_API_KEY"


async def _app_messages(
    client: AppClient, session_id: str
) -> list[dict[str, Any]] | None:
    """The app's messages for `session_id`, or `None` when the app can't be reached.

    An unreachable or erroring app degrades the turn list to span-only rows
    rather than failing the request.
    """
    try:
        return await client.messages(UUID(session_id))
    except (httpx.HTTPError, AppError, ValueError):
        logger.warning(
            "could not list app messages, degrading to span-derived turns",
            exc_info=True,
        )
        return None


def _parse_ref(ref: str) -> tuple[str, str]:
    """Split a `<session_id>/<message_id>` ref, requiring both parts UUID-shaped."""
    parts = ref.split("/")
    if len(parts) != _REF_PART_COUNT:
        raise HTTPException(status_code=_UNPROCESSABLE, detail="malformed ref")
    session_id, message_id = parts
    try:
        UUID(session_id)
        UUID(message_id)
    except ValueError as exc:
        raise HTTPException(status_code=_UNPROCESSABLE, detail="malformed ref") from exc
    return session_id, message_id


def _get_prompt_document(
    store: SpanStore, session_id: str, message_id: str
) -> PromptDocument:
    """A turn's `PromptDocument`, 404 when unknown, 409 with no model request yet."""
    spans = store.spans_for_message(session_id, message_id)
    if not spans:
        raise HTTPException(status_code=_NOT_FOUND, detail="unknown turn")
    try:
        return prompt_document(session_id, message_id, spans)
    except NoModelRequest as exc:
        raise HTTPException(
            status_code=_CONFLICT, detail=_NO_MODEL_REQUEST_DETAIL
        ) from exc


def _require_receiver_token(request: Request) -> None:
    """401 unless the bearer token matches `receiver_token`; a no-op when unset."""
    token = request.app.state.config.receiver_token
    if token is None:
        return
    scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
    expected = token.get_secret_value().encode()
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        supplied.encode(), expected
    ):
        raise HTTPException(
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
            detail="unauthorized",
        )


def _decode_or_error(body: bytes) -> list[SpanRecord] | Response:
    """`body`'s decoded spans, or the `_BAD_REQUEST` `Response` to return as-is."""
    try:
        return decode_traces(body)
    except OtlpDecodeError as exc:
        return Response(status_code=_BAD_REQUEST, content=str(exc))


async def _ingest_and_publish(
    store: SpanStore, broker: SpanBroker, spans: list[SpanRecord]
) -> None:
    """Ingest `spans` off the event loop, then publish whatever it attributed."""
    attributed = await asyncio.to_thread(store.ingest, spans)
    broker.publish(attributed)


@asynccontextmanager
async def _proxy_errors() -> AsyncIterator[None]:
    """Map a proxied app call's failure to the matching HTTPException.

    `AppError` becomes an `HTTPException` with the same status and detail;
    `httpx.HTTPError` (an unreachable app, a timeout) becomes a uniform 502.
    Every proxy route below runs its app call under this.
    """
    try:
        yield
    except AppError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=_APP_UNREACHABLE_STATUS, detail=_APP_UNREACHABLE_DETAIL
        ) from exc


def _get_prompt_diff(store: SpanStore, a: str, b: str) -> PromptDiff:
    """The `PromptDiff` of the two `<session_id>/<message_id>` refs `a` and `b`."""
    session_a, message_a = _parse_ref(a)
    session_b, message_b = _parse_ref(b)
    doc_a = _get_prompt_document(store, session_a, message_a)
    doc_b = _get_prompt_document(store, session_b, message_b)
    return prompt_diff(doc_a, doc_b)


def _new_session_row(app_row: dict[str, Any]) -> SessionRow:
    """The merged `SessionRow` for a session the console just had the app create.

    `known_to_app` is always True and every span-derived field is zero/None -
    nothing has traced through the receiver for a session that was only just
    created.
    """
    updated_at = parse_app_datetime(app_row.get("updated_at"))
    return SessionRow(
        id=str(app_row["id"]),
        name=app_row.get("name"),
        model=app_row.get("model"),
        project_id=app_row.get("project_id"),
        created_at=parse_app_datetime(app_row.get("created_at")),
        updated_at=updated_at,
        known_to_app=True,
        turns=0,
        input_tokens=0,
        output_tokens=0,
        last_span_at=None,
        last_activity=updated_at,
        batch=None,
        interview=None,
        status=None,
    )


def _get_sim(request: Request, config: BenchConfig) -> SimUser:
    """The request's `SimUser`, building and caching one on first use.

    The injected sim (`create_app(sim=...)`) always wins; otherwise one is
    built lazily here and cached on `app.state`, and only once
    `config.sim_api_key` is set - the 409 detail names the env var so a
    console operator knows what to configure.
    """
    sim: SimUser | None = request.app.state.sim
    if sim is not None:
        return sim
    if config.sim_api_key is None:
        raise HTTPException(status_code=_CONFLICT, detail=_SIM_NOT_CONFIGURED_DETAIL)
    sim = SimUser(config)
    request.app.state.sim = sim
    return sim


async def _primed_turn(
    client: AppClient, session_id: UUID, content: str
) -> tuple[tuple[str, dict[str, Any]], AsyncGenerator[tuple[str, dict[str, Any]]]]:
    """Post `content` and take the turn relay's first frame, the `message` one.

    The post runs inside the relay, so an app failure raises before any SSE.
    """
    frames = compose_stream(client, session_id, content)
    async with _proxy_errors():
        first = await anext(frames)
    return first, frames


async def _relay(
    first: tuple[str, dict[str, Any]],
    frames: AsyncGenerator[tuple[str, dict[str, Any]]],
    *,
    lead: tuple[str, dict[str, Any]] | None = None,
) -> AsyncGenerator[tuple[str, dict[str, Any]]]:
    """`lead` if any, then `first`, then the rest of `frames`; closes `frames`."""
    try:
        if lead is not None:
            yield lead
        yield first
        async for frame in frames:
            yield frame
    finally:
        await frames.aclose()


def _add_acting_routes(app: FastAPI, config: BenchConfig) -> None:
    """Register the routes that act as the user, covering personas, new
    sessions, compose and sim-reply."""

    @app.get("/api/personas")
    async def get_personas() -> list[Persona]:
        return personas()

    @app.post("/api/sessions", status_code=201)
    async def create_new_session(
        body: NewSessionRequest, request: Request
    ) -> SessionRow:
        client: AppClient = request.app.state.client
        async with _proxy_errors():
            app_row = await client.create_session(
                body.project_id,
                body.name,
                model=body.model,
                instructions=body.instructions,
            )
        return _new_session_row(app_row)

    @app.post("/api/sessions/{session_id}/compose")
    async def compose(
        session_id: UUID, body: ComposeRequest, request: Request
    ) -> Response:
        client: AppClient = request.app.state.client
        first, frames = await _primed_turn(client, session_id, body.content)
        return sse_response(_relay(first, frames))

    @app.post("/api/sessions/{session_id}/sim-reply")
    async def sim_reply(
        session_id: UUID, body: SimReplyRequest, request: Request
    ) -> Response:
        client: AppClient = request.app.state.client
        try:
            instructions = persona_instructions(body.persona)
        except UnknownPersonaError as exc:
            raise HTTPException(status_code=_NOT_FOUND, detail=str(exc)) from exc
        sim = _get_sim(request, config)

        async with _proxy_errors():
            rows = await client.messages(session_id)
        dialog = dialog_from_messages(rows)
        try:
            reply = await sim.reply(instructions, dialog)
        except AgentRunError as exc:
            detail = (
                f"sim reply failed calling {config.sim_model} at "
                f"{config.sim_base_url}: {exc}"
            )
            raise HTTPException(
                status_code=_APP_UNREACHABLE_STATUS, detail=detail
            ) from exc

        first, frames = await _primed_turn(client, session_id, reply.text)
        sim_frame = ("sim", {"text": reply.text, "tokens": reply.tokens.model_dump()})
        return sse_response(_relay(first, frames, lead=sim_frame))


def _add_proxy_routes(app: FastAPI) -> None:
    """Register the routes that proxy reads from the app, covering session
    detail and its sub-resources, projects, models."""

    @app.get("/api/sessions/{session_id}")
    async def get_session_detail(session_id: str, request: Request) -> SessionRow:
        row = await get_session(
            request.app.state.store,
            request.app.state.client,
            request.app.state.batches,
            session_id,
        )
        if row is None:
            raise HTTPException(status_code=_NOT_FOUND, detail="unknown session")
        return row

    @app.get("/api/sessions/{session_id}/messages")
    async def get_session_messages(
        session_id: UUID, request: Request
    ) -> list[dict[str, Any]]:
        async with _proxy_errors():
            try:
                rows: list[dict[str, Any]] = await request.app.state.client.messages(
                    session_id
                )
            except AppError as exc:
                # Another user's session: the app has no messages for this
                # account, so they come only from spans.
                if exc.status == _NOT_FOUND:
                    return []
                raise
            return rows

    @app.get("/api/sessions/{session_id}/artifacts")
    async def get_session_artifacts(
        session_id: UUID, request: Request
    ) -> ArtifactsView:
        client: AppClient = request.app.state.client
        async with _proxy_errors():
            study = await client.study(session_id)
        content = {"specs.yaml": None, "bundle.yaml": None}
        if study is not None:
            content = {
                "specs.yaml": study.get("specs"),
                "bundle.yaml": study.get("bundle"),
            }
        return ArtifactsView(
            artifacts=[
                SessionArtifact(
                    name=name,
                    content=None
                    if value is None
                    else yaml.safe_dump(value, sort_keys=False),
                )
                for name, value in content.items()
            ],
            snapshots=[StudySnapshot.from_study(study, s) for s in _SNAPSHOT_STAGES],
        )

    @app.get("/api/sessions/{session_id}/runs")
    async def get_session_runs(session_id: UUID, request: Request) -> list[SessionRun]:
        client: AppClient = request.app.state.client
        async with _proxy_errors():
            messages = await client.messages(session_id)
        runs = session_runs(messages)
        for run in runs:
            try:
                detail = await client.run(run.run_id)
            except (AppError, httpx.HTTPError):
                logger.warning(
                    "could not fetch run detail, leaving status unset",
                    extra={"run_id": run.run_id},
                    exc_info=True,
                )
                continue
            run.status = str(detail["status"])
        return runs

    @app.get("/api/sessions/{session_id}/figures")
    async def get_session_figures(
        session_id: UUID, request: Request
    ) -> list[SessionFigure]:
        async with _proxy_errors():
            messages = await request.app.state.client.messages(session_id)
        return session_figures(messages)

    @app.get("/api/projects")
    async def get_projects(request: Request) -> list[dict[str, Any]]:
        async with _proxy_errors():
            rows: list[dict[str, Any]] = await request.app.state.client.list_projects()
            return rows

    @app.get("/api/models")
    async def get_models(request: Request) -> ModelsResponse:
        async with _proxy_errors():
            version = await request.app.state.client.version()
        return ModelsResponse(
            agent=str(version["agent"]), models=version["agent_models"]
        )


def _seed_owned_state(
    app: FastAPI,
    store: SpanStore | None,
    client: AppClient | None,
    sim: SimUser | None,
    batches: BatchStore | None,
    triggers: TriggerStore | None = None,
) -> None:
    """Land caller-owned `store`/`client`/`sim` on `app.state` up front.

    `httpx.ASGITransport` - what tests use - never runs the lifespan, so
    anything the caller passed in must be visible before the first request,
    not just from the lifespan's own assignment of what it owns.
    """
    if store is not None:
        app.state.store = store
    if batches is not None:
        app.state.batches = batches
    if client is not None:
        app.state.client = client
    if triggers is not None:
        app.state.triggers = triggers
    app.state.sim = sim


def _make_runner(
    app: FastAPI, config: BenchConfig, starter: Starter | None
) -> BatchRunner:
    return BatchRunner(
        app.state.batches,
        app.state.triggers,
        app.state.client,
        config,
        starter or SubprocessStarter(),
    )


def create_app(  # noqa: PLR0915 - one route per resource
    config: BenchConfig,
    *,
    store: SpanStore | None = None,
    client: AppClient | None = None,
    sim: SimUser | None = None,
    batches: BatchStore | None = None,
    triggers: TriggerStore | None = None,
    starter: Starter | None = None,
) -> FastAPI:
    """Build the testbench app.

    `store`/`client`/`batches` passed in are owned by the caller: they land on
    `app.state` immediately (before the lifespan ever runs, since
    `httpx.ASGITransport` - what tests use - never runs it), and the lifespan
    only opens and closes the ones not given. `sim` always wins over a
    config-backed one, which the first sim-reply builds lazily instead
    (`_get_sim`).
    """
    owns_store = store is None
    owns_client = client is None
    owns_batches = batches is None
    owns_triggers = triggers is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if owns_store:
            app.state.store = SpanStore(config.db_path)
        if owns_batches:
            app.state.batches = BatchStore(config.db_path)
        if owns_client:
            app.state.client = AppClient(config)
        if owns_triggers:
            app.state.triggers = TriggerStore(config.db_path)
        if not hasattr(app.state, "runner"):
            app.state.runner = _make_runner(app, config, starter)
        runner: BatchRunner = app.state.runner
        runner.recover()
        sweep = asyncio.create_task(
            sweep_forever(app.state.store, app.state.client, config, app.state.batches)
        )
        worker = asyncio.create_task(runner.work_forever())
        ticker = asyncio.create_task(runner.tick_forever())
        try:
            yield
        finally:
            runner.shutdown()
            for task in (sweep, worker, ticker):
                task.cancel()
            for task in (sweep, worker, ticker):
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if owns_client:
                await app.state.client.__aexit__(None, None, None)
            if owns_triggers:
                app.state.triggers.close()
            if owns_batches:
                app.state.batches.close()
            if owns_store:
                app.state.store.close()

    app = FastAPI(lifespan=lifespan)
    app.state.config = config
    app.state.broker = SpanBroker()
    _seed_owned_state(app, store, client, sim, batches, triggers)
    if batches is not None and triggers is not None and client is not None:
        app.state.runner = _make_runner(app, config, starter)
    app.include_router(trigger_router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz(request: Request) -> Response:
        try:
            await asyncio.to_thread(request.app.state.store.ping)
        except sqlite3.Error:
            logger.exception("health check: store unavailable")
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.post("/v1/traces", dependencies=[Depends(_require_receiver_token)])
    async def receive_traces(request: Request) -> Response:
        content_type = request.headers.get("content-type", "")
        if not content_type.startswith(_PROTOBUF_CONTENT_TYPE):
            return Response(status_code=_UNSUPPORTED_MEDIA_TYPE)

        decoded = _decode_or_error(await request.body())
        if isinstance(decoded, Response):
            return decoded

        await _ingest_and_publish(
            request.app.state.store, request.app.state.broker, decoded
        )
        return Response(
            content=ExportTraceServiceResponse().SerializeToString(),
            media_type=_PROTOBUF_CONTENT_TYPE,
        )

    @app.get("/api/sessions")
    async def get_sessions(
        request: Request, batch: str | None = None, status: str | None = None
    ) -> list[SessionRow]:
        return await list_sessions(
            request.app.state.store,
            request.app.state.client,
            request.app.state.batches,
            batch=batch,
            status=status,
        )

    @app.get("/api/sessions/{session_id}/turns")
    async def get_turns(session_id: str, request: Request) -> list[Turn]:
        store: SpanStore = request.app.state.store
        turn_spans = store.turn_spans(session_id)
        messages = await _app_messages(request.app.state.client, session_id)
        return build_turns(
            messages,
            turn_spans,
            lambda message_id: store.spans_for_message(session_id, message_id),
        )

    @app.get("/api/sessions/{session_id}/turns/{message_id}/spans")
    async def get_turn_spans(
        session_id: str, message_id: str, request: Request
    ) -> list[SpanNode]:
        store: SpanStore = request.app.state.store
        spans = store.spans_for_message(session_id, message_id)
        if not spans:
            raise HTTPException(status_code=_NOT_FOUND, detail="no spans for this turn")
        return build_tree(spans)

    @app.get("/api/sessions/{session_id}/live")
    async def get_live(session_id: str, request: Request) -> Response:
        return live_stream_response(request.app.state.broker, session_id)

    @app.get("/api/spans/{span_id}")
    async def get_span(span_id: str, request: Request) -> SpanDetail:
        store: SpanStore = request.app.state.store
        span = store.span(span_id)
        if span is None:
            raise HTTPException(status_code=_NOT_FOUND, detail="span not found")
        return span_detail(span)

    @app.get("/api/sessions/{session_id}/turns/{message_id}/prompt")
    async def get_turn_prompt(
        session_id: str, message_id: str, request: Request
    ) -> PromptDocument:
        return _get_prompt_document(request.app.state.store, session_id, message_id)

    @app.get("/api/prompt-diff")
    async def get_prompt_diff(a: str, b: str, request: Request) -> PromptDiff:
        return _get_prompt_diff(request.app.state.store, a, b)

    _add_proxy_routes(app)
    _add_acting_routes(app, config)

    if (_STATIC_DIR / "index.html").exists():
        app.mount("/", _SpaStaticFiles(directory=_STATIC_DIR, html=True), name="static")

    return app


class _SpaStaticFiles(StaticFiles):
    """Static files that serve index.html for unknown non-API paths.

    The console is a client-routed SPA, so a deep link like /sessions/{id}
    must load index.html; API paths keep their real 404.
    """

    async def get_response(self, path: str, scope: Scope) -> StarletteResponse:
        request_path = str(scope.get("path", ""))
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != _NOT_FOUND or request_path.startswith(
                ("/api/", "/v1/")
            ):
                raise
            return await super().get_response("index.html", scope)
        if response.status_code == _NOT_FOUND and not request_path.startswith(
            ("/api/", "/v1/")
        ):
            return await super().get_response("index.html", scope)
        return response
