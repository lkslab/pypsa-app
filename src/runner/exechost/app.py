"""The exec-host FastAPI app, `JobSurface` on `/jobs` and `ExecRuntime` on `/calls`.

Lifespan startup errors must propagate, that is the boot refusal.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from runner.backend import ShellBackend, build_backend
from runner.control import Stream
from runner.envstore import EnvRef
from runner.errors import (
    ExecutorError,
    LaunchError,
    PathOutsideRootError,
    TransportError,
)
from runner.exechost.auth import UnauthorizedError, bearer_dependency
from runner.exechost.settings import ExecHostSettings, VmSettings
from runner.exechost.wire import (
    ERROR_STATUS,
    STREAM_NO_RESULT,
    CallRequest,
    EnsureEnvRequest,
    ErrorBody,
    WriteTextRequest,
    error_body,
)
from runner.models import HealthResponse, JobCreate, JobStatusResponse, TailResponse
from runner.percall.executor import ExecResult
from runner.percall.runtime import ExecRuntime, build_runtime
from runner.protocols import JobSurface
from runner.vm import MicroVMRuntime, MicroVMTransport, VmCap, VmHost

logger = logging.getLogger(__name__)

_DISCONNECT_POLL = 0.5
_CLIENT_CLOSED = 499
_SERVER_ERROR = 500
_INSTALL_RESERVED = "the install job class is reserved for the exec host's env store"


class ClientGoneError(Exception):
    """The client disconnected while its call was running."""


def build_surfaces(
    settings: ExecHostSettings,
) -> tuple[JobSurface, ExecRuntime, VmHost | None]:
    """The shell, runtime and `VmHost` for `settings`, sharing one `VmCap` under
    `microvm`."""
    vm = VmSettings()
    config = settings.runner_config(vm)
    if settings.runtime == "microvm":
        cap = VmCap(settings.max_vms, settings.busy_wait)
        host = VmHost(vm, cap)
        microvm = MicroVMRuntime(host)
        shell = ShellBackend(MicroVMTransport(config, host), config, microvm.envs())
        return shell, microvm, host
    runtime = build_runtime(
        settings.runtime,
        pixi=config.pixi,
        pixi_path=settings.pixi_path,
        install_timeout=config.install_timeout,
    )
    return build_backend(config, runtime.envs()), runtime, None


async def _until_disconnect[T](request: Request, awaitable: Awaitable[T]) -> T:
    """Await `awaitable`, raising `ClientGoneError` and cancelling it on disconnect."""
    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=_DISCONNECT_POLL)
            if done:
                return task.result()
            if await request.is_disconnected():
                raise ClientGoneError
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
            if not task.cancelled() and (failure := task.exception()) is not None:
                logger.warning(
                    "cancelled call failed during teardown", exc_info=failure
                )


def _json(status: int, body: ErrorBody) -> JSONResponse:
    return JSONResponse(status_code=status, content=body.model_dump())


async def _handle_runner_error(_request: Request, exc: Exception) -> JSONResponse:
    mapped = error_body(exc)
    if mapped is None:  # pragma: no cover
        raise exc
    if mapped[0] >= _SERVER_ERROR:
        logger.warning("exec-host request failed: %s", mapped[1].error, exc_info=exc)
    return _json(*mapped)


async def _handle_unauthorized(_request: Request, exc: Exception) -> JSONResponse:
    response = _json(401, ErrorBody(error="UnauthorizedError", detail=str(exc)))
    response.headers["WWW-Authenticate"] = "Bearer"
    return response


async def _handle_client_gone(_request: Request, _exc: Exception) -> Response:
    return Response(status_code=_CLIENT_CLOSED)


def _ndjson(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload) + "\n").encode()


def _get_shell(request: Request) -> JobSurface:
    shell: JobSurface = request.app.state.shell
    return shell


def _get_runtime(request: Request) -> ExecRuntime:
    runtime: ExecRuntime = request.app.state.runtime
    return runtime


def confine(raw: str, root: Path) -> Path:
    """`raw` resolved, if absolute and strictly inside `root`."""
    msg = "path must be absolute and inside the projects root"
    path = Path(raw)
    if not path.is_absolute():
        raise PathOutsideRootError(msg)
    try:
        resolved = path.resolve()
    except ValueError:
        raise PathOutsideRootError(msg) from None
    if resolved == root or not resolved.is_relative_to(root):
        raise PathOutsideRootError(msg)
    return resolved


def _get_root(request: Request) -> Path:
    root: Path = request.app.state.projects_root
    return root


RootDep = Annotated[Path, Depends(_get_root)]


def _confined_workdir(root: RootDep, workdir: Annotated[str, Query()]) -> str:
    return str(confine(workdir, root))


ShellDep = Annotated[JobSurface, Depends(_get_shell)]
RuntimeDep = Annotated[ExecRuntime, Depends(_get_runtime)]
WorkdirQuery = Annotated[str, Depends(_confined_workdir)]


def _job_routes(secured: APIRouter) -> None:
    @secured.put("/jobs/{job_id}", status_code=201)
    async def create_job(
        job_id: str,
        spec: JobCreate,
        response: Response,
        backend: ShellDep,
        root: RootDep,
    ) -> JobStatusResponse:
        spec = spec.model_copy(
            update={"workdir_path": str(confine(spec.workdir_path, root))}
        )
        status, created = await backend.create(job_id, spec)
        response.status_code = 201 if created else 200
        return status

    @secured.get("/jobs/{job_id}")
    async def job_status(
        job_id: str, workdir: WorkdirQuery, backend: ShellDep
    ) -> JobStatusResponse:
        return await backend.status(job_id, workdir)

    @secured.get("/jobs/{job_id}/tail")
    async def job_tail(
        job_id: str,
        workdir: WorkdirQuery,
        stream: Stream,
        backend: ShellDep,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1)] = 65536,
    ) -> TailResponse:
        return await backend.tail(job_id, workdir, stream, offset, limit)

    @secured.post("/jobs/{job_id}/cancel")
    async def job_cancel(
        job_id: str, workdir: WorkdirQuery, backend: ShellDep
    ) -> JobStatusResponse:
        return await backend.cancel(job_id, workdir)

    @secured.delete("/jobs/{job_id}", status_code=204)
    async def job_delete(
        job_id: str, workdir: WorkdirQuery, backend: ShellDep
    ) -> Response:
        await backend.delete(job_id, workdir)
        return Response(status_code=204)


def _refuse_install(body: CallRequest) -> None:
    if body.job == "install":
        raise ExecutorError(_INSTALL_RESERVED)


def _env_routes(secured: APIRouter) -> None:
    @secured.post("/envs/ensure")
    async def ensure_env(
        body: EnsureEnvRequest, request: Request, backend: ShellDep, root: RootDep
    ) -> EnvRef:
        workdir = str(confine(body.workdir, root))
        ref = await _until_disconnect(request, backend.ensure_env(workdir))
        if ref is None:
            msg = "this exec host has no environment store"
            raise LaunchError(msg)
        return ref


def _call_routes(secured: APIRouter) -> None:
    @secured.post("/calls/run")
    async def call_run(
        body: CallRequest, request: Request, active: RuntimeDep, root: RootDep
    ) -> ExecResult:
        _refuse_install(body)
        cwd = confine(body.cwd, root)
        return await _until_disconnect(
            request,
            active.executor().run(
                body.argv,
                cwd,
                body.timeout,
                body.output_cap,
                job=body.job,
                stage=body.stage,
                policy=body.policy,
            ),
        )

    @secured.post("/calls/stream")
    async def call_stream(
        body: CallRequest, request: Request, active: RuntimeDep, root: RootDep
    ) -> StreamingResponse:
        _refuse_install(body)
        cwd = confine(body.cwd, root)
        items = active.executor().stream(
            body.argv,
            cwd,
            body.timeout,
            body.output_cap,
            job=body.job,
            stage=body.stage,
            policy=body.policy,
        )

        async def first() -> str | ExecResult:
            return await anext(items)

        # Pulled first so a start failure maps to its status, not a truncated 200.
        try:
            head = await _until_disconnect(request, first())
        except StopAsyncIteration:
            raise TransportError(STREAM_NO_RESULT) from None
        except BaseException:
            await items.aclose()
            raise

        async def body_lines() -> AsyncGenerator[bytes]:
            async with contextlib.aclosing(items):
                try:
                    item: str | ExecResult = head
                    while True:
                        if isinstance(item, ExecResult):
                            yield _ndjson({"result": item.model_dump()})
                            return
                        yield _ndjson({"line": item})
                        item = await anext(items)
                except StopAsyncIteration:
                    yield _ndjson(
                        {
                            "error": ErrorBody(
                                error="TransportError",
                                detail=STREAM_NO_RESULT,
                            ).model_dump()
                        }
                    )
                except Exception as exc:
                    mapped = error_body(exc)
                    if mapped is None:
                        raise
                    if mapped[0] >= _SERVER_ERROR:
                        logger.warning(
                            "call stream failed: %s", mapped[1].error, exc_info=exc
                        )
                    yield _ndjson({"error": mapped[1].model_dump()})

        return StreamingResponse(body_lines(), media_type="application/x-ndjson")

    @secured.post("/calls/write-text", status_code=204)
    async def call_write_text(
        body: WriteTextRequest, request: Request, active: RuntimeDep, root: RootDep
    ) -> Response:
        cwd = confine(body.cwd, root)
        await _until_disconnect(
            request,
            active.executor().write_text(
                body.path, body.content, cwd, policy=body.policy
            ),
        )
        return Response(status_code=204)


def _secured_router(settings: ExecHostSettings) -> APIRouter:
    secured = APIRouter(dependencies=[Depends(bearer_dependency(settings.secret))])
    _job_routes(secured)
    _call_routes(secured)
    _env_routes(secured)
    return secured


def create_app(
    settings: ExecHostSettings,
    *,
    shell: JobSurface | None = None,
    runtime: ExecRuntime | None = None,
) -> FastAPI:
    """Build the exec-host app, `shell` and `runtime` defaulting to built ones."""

    projects_root = Path(settings.projects_root).resolve()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_shell, active_runtime = shell, runtime
        host: VmHost | None = None
        if active_shell is None or active_runtime is None:
            built_shell, built_runtime, host = build_surfaces(settings)
            active_shell = active_shell or built_shell
            active_runtime = active_runtime or built_runtime
        app.state.shell = active_shell
        app.state.runtime = active_runtime
        app.state.projects_root = projects_root
        if host is not None:
            await host.start()
        try:
            await active_shell.start()
            try:
                await active_runtime.start()
            except BaseException:
                await active_shell.stop()
                raise
            try:
                yield
            finally:
                try:
                    await active_runtime.stop()
                finally:
                    await active_shell.stop()
        finally:
            if host is not None:
                await host.stop()

    app = FastAPI(title="pypsa-app exec host", lifespan=lifespan)
    for cls in ERROR_STATUS:
        app.add_exception_handler(cls, _handle_runner_error)
    app.add_exception_handler(UnauthorizedError, _handle_unauthorized)
    app.add_exception_handler(ClientGoneError, _handle_client_gone)

    @app.get("/health")
    async def health(backend: ShellDep) -> HealthResponse:
        return await backend.health()

    app.include_router(_secured_router(settings))
    return app
