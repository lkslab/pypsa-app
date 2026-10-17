"""HTTP client for the exec host, implementing `JobSurface` and `Executor`.

`RemoteRuntime` wraps it as an `ExecRuntime` so the agent runs tool calls on
the exec host the same way it would run them in process.
"""

import json
import logging
from collections.abc import AsyncGenerator, Mapping
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from runner.control import Stream
from runner.exechost.wire import (
    CallRequest,
    ErrorBody,
    WriteTextRequest,
    exception_for,
)
from runner.models import HealthResponse, JobCreate, JobStatusResponse, TailResponse
from runner.percall.executor import ExecResult, JobClass
from runner.percall.policy import MountPolicy
from runner.percall.runtime import Runtime, RuntimeHealth
from runner.transport import TransportError

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT = 10.0
_HTTP_ERROR = 400


def _error_for(response: httpx.Response) -> Exception:
    """The exception a non-2xx `response` stands for."""
    try:
        return exception_for(ErrorBody.model_validate_json(response.content))
    except ValidationError:
        msg = f"exec host answered {response.status_code} with a non-JSON error body"
        return TransportError(msg)


class ExecHostClient:
    """Talks to `exec-host`; every failure surfaces as a runner exception."""

    def __init__(
        self,
        base_url: str,
        secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.image_digest: str | None = None
        self._http = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(_CONNECT_TIMEOUT, read=None),
            headers={"Authorization": f"Bearer {secret}"},
            transport=transport,
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
    ) -> httpx.Response:
        try:
            response = await self._http.request(method, url, json=json, params=params)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            msg = f"exec host unreachable: {exc!r}"
            raise TransportError(msg) from exc
        if response.status_code >= _HTTP_ERROR:
            raise _error_for(response)
        return response

    async def start(self) -> None:
        health = await self.health()
        self.image_digest = health.image_digest

    async def stop(self) -> None:
        await self._http.aclose()

    async def aclose(self) -> None:
        await self.stop()

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        response = await self._request(
            "PUT", f"/jobs/{job_id}", json=spec.model_dump(mode="json")
        )
        return JobStatusResponse.model_validate(response.json()), (
            response.status_code == 201  # noqa: PLR2004 HTTP Created
        )

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        response = await self._request(
            "GET", f"/jobs/{job_id}", params={"workdir": workdir}
        )
        return JobStatusResponse.model_validate(response.json())

    async def tail(
        self, job_id: str, workdir: str, stream: Stream, offset: int, limit: int
    ) -> TailResponse:
        response = await self._request(
            "GET",
            f"/jobs/{job_id}/tail",
            params={
                "workdir": workdir,
                "stream": stream,
                "offset": offset,
                "limit": limit,
            },
        )
        return TailResponse.model_validate(response.json())

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        response = await self._request(
            "POST", f"/jobs/{job_id}/cancel", params={"workdir": workdir}
        )
        return JobStatusResponse.model_validate(response.json())

    async def delete(self, job_id: str, workdir: str) -> None:
        await self._request("DELETE", f"/jobs/{job_id}", params={"workdir": workdir})

    async def health(self) -> HealthResponse:
        try:
            response = await self._http.get("/health")
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            msg = f"exec host unreachable: {exc!r}"
            raise TransportError(msg) from exc
        if response.status_code >= _HTTP_ERROR:
            raise _error_for(response)
        return HealthResponse.model_validate(response.json())

    @staticmethod
    def _call(
        argv: list[str],
        cwd: Path,
        timeout: int,
        output_cap: int,
        job: JobClass,
        stage: Mapping[str, str] | None,
        policy: MountPolicy,
    ) -> dict[str, Any]:
        return CallRequest(
            argv=argv,
            cwd=str(cwd),
            timeout=timeout,
            output_cap=output_cap,
            job=job,
            stage=dict(stage) if stage is not None else None,
            policy=policy,
        ).model_dump(mode="json")

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        stage: Mapping[str, str] | None = None,
        policy: MountPolicy = MountPolicy(),
    ) -> ExecResult:
        body = self._call(argv, cwd, timeout, output_cap, job, stage, policy)
        response = await self._request("POST", "/calls/run", json=body)
        return ExecResult.model_validate(response.json())

    async def stream(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        stage: Mapping[str, str] | None = None,
        policy: MountPolicy = MountPolicy(),
    ) -> AsyncGenerator[str | ExecResult]:
        body = self._call(argv, cwd, timeout, output_cap, job, stage, policy)
        try:
            async with self._http.stream(
                "POST", "/calls/stream", json=body
            ) as response:
                if response.status_code >= _HTTP_ERROR:
                    await response.aread()
                    raise _error_for(response)
                async for raw in response.aiter_lines():
                    if not raw:
                        continue
                    item = json.loads(raw)
                    if "line" in item:
                        yield item["line"]
                    elif "result" in item:
                        yield ExecResult.model_validate(item["result"])
                        return
                    elif "error" in item:
                        raise exception_for(ErrorBody.model_validate(item["error"]))
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            msg = f"exec host unreachable: {exc!r}"
            raise TransportError(msg) from exc
        msg = "call stream ended without a result"
        raise TransportError(msg)

    async def write_text(
        self,
        path: str,
        content: str,
        cwd: Path,
        *,
        policy: MountPolicy = MountPolicy(),
    ) -> None:
        body = WriteTextRequest(
            path=path, content=content, cwd=str(cwd), policy=policy
        ).model_dump(mode="json")
        await self._request("POST", "/calls/write-text", json=body)


class RemoteRuntime:
    """An `ExecRuntime` whose executor is an `ExecHostClient`."""

    name: Runtime = "exec-host"
    exec_allowed = True

    def __init__(self, client: ExecHostClient) -> None:
        self._client = client

    async def start(self) -> None:
        try:
            await self._client.start()
        except TransportError:
            # The agent can boot before the exec host does.
            logger.warning("exec host not reachable yet", exc_info=True)

    async def stop(self) -> None:
        await self._client.stop()

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            runtime="exec-host", image_digest=self._client.image_digest
        )

    def executor(self) -> ExecHostClient:
        return self._client
