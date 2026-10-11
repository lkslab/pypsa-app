"""Scripted in-process agents for the api's turn and report-run tests.

`FakeAgent` answers `POST /turns` with 202 and runs its script as a detached
task, pushing each event to the api's push route over `StreamingASGITransport`
with the request's own turn token, the way the real agent does. Between events
it can hold at a `Pause`, sending keepalives so a cancel flag still reaches it
through the ack, and it ends a cancelled turn with the final cancelled batch.

`FakeCellAgent` is the same for report cell runs: `POST /cell-runs`, pushing to
the job's own `push_url` with the job's token.
"""

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI

from agent_contract.schemas import (
    CellRunJob,
    PushAck,
    PushBatch,
    PushEvent,
    TurnRequest,
)
from pypsa_app.backend.services.agent import endpoint
from tests.helpers.agent_asgi import StreamingASGITransport

KEEPALIVE = 0.02


@dataclass
class Emit:
    event: str
    data: dict[str, Any]


@dataclass
class Pause:
    """Hold until ``gate`` is set or a push is acked with cancel."""

    gate: asyncio.Event


Step = Emit | Pause


def delta(text: str) -> Emit:
    return Emit("text-delta", {"delta": text})


class _Gone(Exception):  # noqa: N818 control flow, not an error
    """The api answered 410: the turn's row is gone and the agent stops."""


class FakeAgent:
    """The agent side of a turn, scripted.

    ``api`` is the app the pushes go to; ``configure`` points the api's
    agent client at this fake.
    """

    def __init__(
        self,
        api: FastAPI,
        script: list[Step] | None = None,
        *,
        resend_final: bool = False,
    ) -> None:
        self.api = api
        self.script: list[Step] = script if script is not None else [delta("hi")]
        self.resend_final = resend_final
        self.requests: list[TurnRequest] = []
        self.pushes: list[PushBatch] = []
        self.acks: list[PushAck] = []
        self.failure: BaseException | None = None
        self.gone = False
        self._tasks: set[asyncio.Task[None]] = set()
        self.app = FastAPI()
        self.app.post("/turns", status_code=202)(self._accept)

    def configure(self) -> None:
        endpoint.configure("http://agent", lambda: StreamingASGITransport(self.app))

    async def _accept(self, request: TurnRequest) -> dict[str, bool]:
        self.requests.append(request)
        task = asyncio.create_task(self._run(request))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"accepted": True}

    async def settled(self, timeout: float = 10) -> None:  # noqa: ASYNC109 bounded wait for the jobs
        """Wait for every started job to finish, re-raising what one hit."""
        if self._tasks:
            await asyncio.wait_for(
                asyncio.gather(*self._tasks, return_exceptions=True), timeout
            )
        if self.failure is not None:
            raise self.failure

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _push(
        self,
        client: httpx.AsyncClient,
        message_id: str,
        events: list[PushEvent],
        final: str | None = None,
    ) -> PushAck:
        batch = PushBatch(events=events, final=final)  # type: ignore[arg-type]
        response = await client.post(
            f"/api/v1/agent/turns/{message_id}/push",
            json=batch.model_dump(mode="json"),
            headers={"Accept": "application/json"},
        )
        if response.status_code == httpx.codes.GONE:
            raise _Gone
        response.raise_for_status()
        self.pushes.append(batch)
        ack = PushAck.model_validate(response.json())
        self.acks.append(ack)
        return ack

    async def _run(self, request: TurnRequest) -> None:
        try:
            await self._script(request)
        except _Gone:
            self.gone = True
        except BaseException as exc:
            if not isinstance(exc, asyncio.CancelledError):
                self.failure = exc
            raise

    async def _script(self, request: TurnRequest) -> None:
        seq = 0
        cancelled = False
        async with httpx.AsyncClient(
            transport=StreamingASGITransport(self.api),
            base_url="http://api",
            headers={"Authorization": f"Bearer {request.app.turn_token}"},
        ) as client:
            for step in self.script:
                if isinstance(step, Emit):
                    seq += 1
                    ack = await self._push(
                        client,
                        request.message_id,
                        [PushEvent(seq=seq, event=step.event, data=step.data)],
                    )
                    cancelled = ack.cancel
                else:
                    while not step.gate.is_set() and not cancelled:
                        ack = await self._push(client, request.message_id, [])
                        cancelled = ack.cancel
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(step.gate.wait(), KEEPALIVE)
                if cancelled:
                    break
            if cancelled:
                final: PushBatch = PushBatch(
                    events=[
                        PushEvent(
                            seq=seq + 1,
                            event="error",
                            data={"kind": "cancelled", "message": "Turn cancelled"},
                        )
                    ],
                    final="cancelled",
                )
            else:
                final = PushBatch(events=[], final="complete")
            for _ in range(2 if self.resend_final else 1):
                await self._push(client, request.message_id, final.events, final.final)


class _Halted(Exception):  # noqa: N818 control flow, not an error
    """The fake agent was killed: it stops pushing, with no final batch."""


class _FollowsApi(httpx.AsyncBaseTransport):
    """Sends each request to whatever app the fake agent currently targets."""

    def __init__(self, agent: "FakeCellAgent") -> None:
        self._agent = agent

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await StreamingASGITransport(self._agent.api).handle_async_request(
            request
        )


def started(index: int) -> Emit:
    return Emit("started", {"index": index})


def cell_done(index: int, cell_hash: str, *outputs: str) -> Emit:
    return Emit(
        "cell",
        {
            "index": index,
            "hash": cell_hash,
            "outputs": [{"type": "stream", "text": text} for text in outputs],
        },
    )


def end(outcome: str = "done", detail: str | None = None) -> Emit:
    return Emit("end", {"outcome": outcome, "detail": detail})


class FakeCellAgent:
    """The agent side of a report cell run, scripted.

    `POST /cell-runs` answers 202 and runs the script detached, pushing to the
    job's `push_url` with its token. A cancel ack ends the job with a
    `cancelled` final batch, a 410 ends it silently. `api` can be re-pointed
    mid-job (a restarted or other replica), and `halt` stops all pushing, as a
    killed agent would.
    """

    def __init__(self, api: FastAPI, script: list[Step] | None = None) -> None:
        self.api = api
        self.script: list[Step] = script if script is not None else [end()]
        self.jobs: list[CellRunJob] = []
        self.pushes: list[PushBatch] = []
        self.acks: list[PushAck] = []
        self.failure: BaseException | None = None
        self.gone = False
        self.cancelled = False
        self.halted = False
        self.start_status = 202
        self.start_detail = "Code execution is disabled on this instance"
        self._tasks: set[asyncio.Task[None]] = set()
        self.app = FastAPI()
        self.app.post("/cell-runs", status_code=202)(self._accept)

    def configure(self) -> None:
        endpoint.configure("http://agent", lambda: StreamingASGITransport(self.app))

    def halt(self) -> None:
        self.halted = True

    async def _accept(self, job: CellRunJob) -> Any:
        if self.start_status != httpx.codes.ACCEPTED:
            from fastapi.responses import (
                JSONResponse,
            )

            return JSONResponse(
                status_code=self.start_status, content={"detail": self.start_detail}
            )
        self.jobs.append(job)
        task = asyncio.create_task(self._run(job))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"accepted": True}

    async def settled(self, timeout: float = 10) -> None:  # noqa: ASYNC109 bounded wait for the jobs
        """Wait for every started job to finish, re-raising what one hit."""
        if self._tasks:
            await asyncio.wait_for(
                asyncio.gather(*self._tasks, return_exceptions=True), timeout
            )
        if self.failure is not None:
            raise self.failure

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _push(
        self,
        client: httpx.AsyncClient,
        job: CellRunJob,
        events: list[PushEvent],
        final: str | None = None,
    ) -> PushAck:
        if self.halted:
            raise _Halted
        batch = PushBatch(events=events, final=final)  # type: ignore[arg-type]
        response = await client.post(
            job.push_url,
            json=batch.model_dump(mode="json"),
            headers={"Accept": "application/json"},
        )
        if response.status_code == httpx.codes.GONE:
            raise _Gone
        response.raise_for_status()
        self.pushes.append(batch)
        ack = PushAck.model_validate(response.json())
        self.acks.append(ack)
        return ack

    async def _run(self, job: CellRunJob) -> None:
        try:
            await self._script(job)
        except _Gone:
            self.gone = True
        except _Halted:
            pass
        except BaseException as exc:
            if not isinstance(exc, asyncio.CancelledError):
                self.failure = exc
            raise

    async def _script(self, job: CellRunJob) -> None:
        seq = 0
        cancelled = False
        async with httpx.AsyncClient(
            transport=_FollowsApi(self),
            base_url="http://api",
            headers={"Authorization": f"Bearer {job.token}"},
        ) as client:
            for step in self.script:
                if isinstance(step, Emit):
                    seq += 1
                    ack = await self._push(
                        client,
                        job,
                        [PushEvent(seq=seq, event=step.event, data=step.data)],
                    )
                    cancelled = ack.cancel
                else:
                    while not step.gate.is_set() and not cancelled:
                        ack = await self._push(client, job, [])
                        cancelled = ack.cancel
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(step.gate.wait(), KEEPALIVE)
                if cancelled:
                    break
            if cancelled:
                self.cancelled = True
                await self._push(client, job, [], "cancelled")
            else:
                await self._push(client, job, [], "complete")
