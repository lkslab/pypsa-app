"""The job surface a compute backend drives, SDK-free.

Implemented by `ShellBackend` in process and the exec-host client over HTTP.
"""

from typing import Protocol

from runner.control import Stream
from runner.envstore import EnvRef
from runner.models import (
    HealthResponse,
    JobCreate,
    JobStatusResponse,
    TailResponse,
    UsageSample,
)


class JobSurface(Protocol):
    @property
    def image_digest(self) -> str | None: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]: ...

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse: ...

    async def tail(
        self, job_id: str, workdir: str, stream: Stream, offset: int, limit: int
    ) -> TailResponse: ...

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse: ...

    async def delete(self, job_id: str, workdir: str) -> None: ...

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]: ...

    async def health(self) -> HealthResponse: ...

    async def ensure_env(self, workdir: str) -> EnvRef | None: ...
