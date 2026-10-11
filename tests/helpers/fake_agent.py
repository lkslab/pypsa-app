"""A scripted in-process agent for the api's turn tests.

`FakeAgent` answers `POST /turns` with 202 and runs its script as a detached
task, pushing each event to the api's push route over `StreamingASGITransport`
with the request's own turn token, the way the real agent does. Between events
it can hold at a `Pause`, sending keepalives so a cancel flag still reaches it
through the ack, and it ends a cancelled turn with the final cancelled batch.
"""

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI

from agent_contract.schemas import PushAck, PushBatch, PushEvent, TurnRequest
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
