"""DomainError, the two handlers install_exception_handlers registers, and the
task-error sanitizer built on top of it.
"""

import uuid
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

from pypsa_app.backend.errors import (
    KINDS,
    ConflictError,
    DomainError,
    ErrorCode,
    NotFoundError,
    TooManyRequestsError,
    UnavailableError,
)
from pypsa_app.backend.kernel.workdir import RunInProgressError, WorkflowNotReadyError
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.agent.errors import ReportConflictError
from pypsa_app.backend.services.projects.workflow import WorkflowReadyError
from pypsa_app.backend.services.reports.report import ReportSaveConflictError
from pypsa_app.backend.utils.errors import sanitize_task_error
from recordstats.errors import StatisticsQueryError

router = APIRouter()


class _CodedError(ConflictError):
    code = ErrorCode.WORKFLOW_NOT_READY


class _ExtraError(_CodedError):
    def extras(self) -> dict:
        return {"run_id": "r1", "current": {}}


@router.get("/kind/{index}")
def _kind(index: int) -> None:
    kind = KINDS[index]
    raise TooManyRequestsError(7) if kind is TooManyRequestsError else kind("nope")


@router.get("/coded")
def _coded() -> None:
    msg = "not yet"
    raise _CodedError(msg)


@router.get("/extra")
def _extra() -> None:
    msg = "more"
    raise _ExtraError(msg)


@router.get("/oops")
def _oops() -> None:
    msg = "surprise"
    raise RuntimeError(msg)


@router.get("/http")
def _http() -> None:
    raise HTTPException(status_code=404, detail="not here")


def build_app(app_factory) -> FastAPI:
    return app_factory((router, ""))


def test_an_unexpected_exception_still_answers_500(app_factory) -> None:
    client = TestClient(build_app(app_factory), raise_server_exceptions=False)
    response = client.get("/oops")

    assert response.status_code == 500
    assert response.json() == {
        "detail": "An internal server error occurred",
        "request_id": None,
    }


def test_an_http_exception_passes_through_untouched(app_factory) -> None:
    response = TestClient(build_app(app_factory)).get("/http")

    assert response.status_code == 404
    assert response.json() == {"detail": "not here"}


def test_str_of_a_domain_error_is_its_detail() -> None:
    exc = DomainError("nope", status_code=418)

    assert str(exc) == exc.detail == "nope"


def test_sanitize_task_error_returns_the_unavailable_detail() -> None:
    assert sanitize_task_error(UnavailableError("x")) == "x"


def test_sanitize_task_error_returns_the_invalid_path_detail() -> None:
    assert sanitize_task_error(NotFoundError("y")) == "y"


def test_sanitize_task_error_hides_the_os_error_path() -> None:
    assert sanitize_task_error(OSError("/secret")) == "An unexpected error occurred"


def test_sanitize_task_error_hides_a_value_error() -> None:
    assert sanitize_task_error(ValueError("x")) == "An unexpected error occurred"


def test_sanitize_task_error_returns_the_statistics_query_error_detail() -> None:
    assert sanitize_task_error(StatisticsQueryError("bad grouper")) == "bad grouper"


_STATUS = [401, 403, 404, 409, 410, 413, 422, 429, 503]


@pytest.mark.parametrize("index", range(len(KINDS)))
def test_each_kind_answers_its_status_with_a_detail_body(app_factory, index) -> None:
    response = TestClient(build_app(app_factory)).get(f"/kind/{index}")

    assert response.status_code == _STATUS[index]
    expected = (
        "Too many requests. Try again in 7 seconds."
        if KINDS[index] is TooManyRequestsError
        else "nope"
    )
    assert response.json() == {"detail": expected}


def test_too_many_requests_carries_retry_after() -> None:
    assert TooManyRequestsError(7).headers == {"Retry-After": "7"}


def test_the_retry_after_header_reaches_the_response(app_factory) -> None:
    index = KINDS.index(TooManyRequestsError)
    response = TestClient(build_app(app_factory)).get(f"/kind/{index}")

    assert response.headers["Retry-After"] == "7"


def test_a_coded_conflict_renders_its_code_beside_the_detail(app_factory) -> None:
    response = TestClient(build_app(app_factory)).get("/coded")

    assert response.status_code == 409
    assert response.json() == {"detail": "not yet", "code": "workflow_not_ready"}


def test_extras_render_after_detail_and_code(app_factory) -> None:
    response = TestClient(build_app(app_factory)).get("/extra")

    assert list(response.json()) == ["detail", "code", "run_id", "current"]


def test_every_survivor_has_a_string_detail() -> None:
    run = SimpleNamespace(
        id=uuid.uuid4(),
        status=RunStatus.RUNNING,
        configfile=None,
        workflow="wf",
    )
    saved = SimpleNamespace(model_dump=lambda mode: {"id": "r"})
    survivors = [
        WorkflowNotReadyError(),
        WorkflowReadyError(),
        RunInProgressError(run),
        ReportConflictError({}),
        ReportSaveConflictError(saved),
    ]

    for exc in survivors:
        assert isinstance(exc.body()["detail"], str)
        assert str(exc) == exc.detail
    assert "code" not in survivors[2].body()
    assert survivors[4].body() == {
        "detail": "This report changed since you opened it.",
        "report": {"id": "r"},
    }


def test_the_error_code_has_exactly_the_five_members() -> None:
    assert {c.name for c in ErrorCode} == {
        "ACCOUNT_PENDING",
        "ACCOUNT_DISABLED",
        "WORKFLOW_READY",
        "WORKFLOW_NOT_READY",
        "REPORT_CONFLICT",
    }
