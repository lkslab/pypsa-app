"""The exec host's wire models and its one exception-to-status table."""

from pydantic import BaseModel

from runner.backend import (
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    RunnerBusyError,
    WorkdirBusyError,
)
from runner.envstore import EnvBusyError, EnvInstallError, NoLockfileError
from runner.percall.executor import (
    ExecutorError,
    JobClass,
    VmBusyError,
    VmStartError,
    WorkdirReadonlyError,
    WriteRefusedError,
)
from runner.percall.policy import MountPolicy
from runner.transport import TransportError
from runner.vmhost import VmHostError, VmImageError

STREAM_NO_RESULT = "call stream ended without a result"


class PathOutsideRootError(ExecutorError):
    """A caller-supplied path is relative or outside the projects root."""


class CallRequest(BaseModel):
    argv: list[str]
    cwd: str
    timeout: int
    output_cap: int
    job: JobClass = "tool"
    stage: dict[str, str] | None = None
    policy: MountPolicy = MountPolicy()


class WriteTextRequest(BaseModel):
    path: str
    content: str
    cwd: str
    policy: MountPolicy = MountPolicy()


class EnsureEnvRequest(BaseModel):
    workdir: str


class ErrorBody(BaseModel):
    error: str
    detail: str


ERROR_STATUS: dict[type[Exception], int] = {
    JobNotFoundError: 404,
    WorkdirBusyError: 409,
    RunnerBusyError: 503,
    VmBusyError: 503,
    TransportError: 503,
    VmImageError: 503,
    VmStartError: 502,
    LaunchError: 500,
    LocalRunsDisabledError: 500,
    VmHostError: 500,
    ValueError: 500,
    WriteRefusedError: 403,
    PathOutsideRootError: 403,
    WorkdirReadonlyError: 403,
    NoLockfileError: 400,
    EnvBusyError: 503,
    EnvInstallError: 400,
    ExecutorError: 400,
}

_BY_NAME: dict[str, type[Exception]] = {cls.__name__: cls for cls in ERROR_STATUS}


def error_class(exc: Exception) -> type[Exception] | None:
    """The table entry nearest `exc` in its MRO, or `None` when unmapped."""
    for cls in type(exc).__mro__:
        if cls in ERROR_STATUS:
            return cls
    return None


def error_body(exc: Exception) -> tuple[int, ErrorBody] | None:
    """The status and body for `exc`, or `None` when the table has no entry."""
    cls = error_class(exc)
    if cls is None:
        return None
    detail = exc.detail if isinstance(exc, ExecutorError) else str(exc)
    return ERROR_STATUS[cls], ErrorBody(error=cls.__name__, detail=detail)


def exception_for(body: ErrorBody) -> Exception:
    """Rebuild the exception `body` names, `TransportError` if unknown."""
    cls = _BY_NAME.get(body.error, TransportError)
    return cls(body.detail)
