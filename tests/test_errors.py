"""DomainError, the two handlers install_exception_handlers registers, and the
task-error sanitizer built on top of it.
"""

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

from pypsa_app.backend.errors import DomainError, ErrorCode
from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.validation import InvalidPathError
from recordstats.errors import StatisticsQueryError

router = APIRouter()


class _ConflictError(DomainError):
    status_code = 409


@router.get("/boom")
def _boom() -> None:
    msg = "nope"
    raise DomainError(msg, status_code=418)


@router.get("/conflict")
def _conflict() -> None:
    msg = "already exists"
    raise _ConflictError(msg)


@router.get("/oops")
def _oops() -> None:
    msg = "surprise"
    raise RuntimeError(msg)


@router.get("/http")
def _http() -> None:
    raise HTTPException(status_code=404, detail="not here")


def build_app(app_factory) -> FastAPI:
    return app_factory((router, ""))


def test_a_domain_error_answers_with_its_own_status_and_detail(app_factory) -> None:
    response = TestClient(build_app(app_factory)).get("/boom")

    assert response.status_code == 418
    assert response.json() == {"detail": "nope"}


def test_a_subclass_uses_its_class_level_status_code(app_factory) -> None:
    response = TestClient(build_app(app_factory)).get("/conflict")

    assert response.status_code == 409
    assert response.json() == {"detail": "already exists"}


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


def test_sanitize_task_error_returns_the_compute_error_detail() -> None:
    assert sanitize_task_error(ComputeError(503, "x")) == "x"


def test_sanitize_task_error_returns_the_invalid_path_detail() -> None:
    assert sanitize_task_error(InvalidPathError(404, "y")) == "y"


def test_sanitize_task_error_still_hides_the_os_error_path() -> None:
    assert sanitize_task_error(OSError("/secret")) == "A file system error occurred"


class _CodedError(DomainError):
    status_code = 409
    code = ErrorCode.WORKFLOW_NOT_READY


@router.get("/coded")
def _coded() -> None:
    msg = "not yet"
    raise _CodedError(msg)


def test_a_coded_domain_error_renders_its_code_beside_the_detail(
    app_factory,
) -> None:
    response = TestClient(build_app(app_factory)).get("/coded")

    assert response.status_code == 409
    assert response.json() == {"detail": "not yet", "code": "workflow_not_ready"}


def test_sanitize_task_error_returns_the_statistics_query_error_detail() -> None:
    assert sanitize_task_error(StatisticsQueryError("bad grouper")) == "bad grouper"
