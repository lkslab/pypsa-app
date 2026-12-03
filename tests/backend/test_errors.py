"""DomainError, the two handlers install_exception_handlers registers, and the
task-error sanitizer built on top of it.
"""

import importlib
import inspect
import pkgutil
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

from pypsa_app.backend.auth.federation import (
    EmailConflictError,
    ProvisioningDisabledError,
)
from pypsa_app.backend.auth.oidc import OIDCError
from pypsa_app.backend.errors import (
    KINDS,
    ConflictError,
    DomainError,
    ErrorCode,
    NotFoundError,
    TooManyRequestsError,
    UnavailableError,
    UnprocessableError,
    recordstats_status,
)
from pypsa_app.backend.models import ProjectRole, RunStatus
from pypsa_app.backend.schemas.report import ReportResponse
from pypsa_app.backend.services.projects.workflow import WorkflowReadyError
from pypsa_app.backend.services.reports.document import ReportConflictError
from pypsa_app.backend.services.runs.live import RunInProgressError
from pypsa_app.backend.utils.errors import sanitize_error
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError
from recordstats import (
    AttributeNotFoundError,
    FlatRecordRequired,
    StaleRecordError,
    StatisticsQueryError,
)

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


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((router, ""),)


def test_an_unexpected_exception_still_answers_500(app: FastAPI) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/oops")

    assert response.status_code == 500
    assert response.json() == {
        "detail": "An internal server error occurred",
        "request_id": None,
    }


def test_an_http_exception_passes_through_untouched(app: FastAPI) -> None:
    response = TestClient(app).get("/http")

    assert response.status_code == 404
    assert response.json() == {"detail": "not here"}


def test_str_of_a_domain_error_is_its_detail() -> None:
    exc = UnprocessableError("nope")

    assert str(exc) == exc.detail == "nope"


def test_sanitize_error_returns_the_unavailable_detail() -> None:
    assert sanitize_error(UnavailableError("x")) == "x"


def test_sanitize_error_returns_the_invalid_path_detail() -> None:
    assert sanitize_error(NotFoundError("y")) == "y"


def test_sanitize_error_hides_the_os_error_path() -> None:
    assert sanitize_error(OSError("/secret")) == "An unexpected error occurred"


def test_sanitize_error_hides_a_value_error() -> None:
    assert sanitize_error(ValueError("x")) == "An unexpected error occurred"


def test_sanitize_error_returns_the_statistics_query_error_detail() -> None:
    assert sanitize_error(StatisticsQueryError("bad grouper")) == "bad grouper"


def test_a_stale_record_maps_to_409() -> None:
    assert recordstats_status(StaleRecordError()) == 409


def test_a_flat_record_refusal_maps_to_422() -> None:
    assert recordstats_status(FlatRecordRequired()) == 422


def test_a_missing_attribute_maps_to_404() -> None:
    assert recordstats_status(AttributeNotFoundError("no such attribute")) == 404


_STATUS = [401, 403, 404, 409, 410, 402, 413, 422, 429, 503]


@pytest.mark.parametrize("index", range(len(KINDS)))
def test_each_kind_answers_its_status_with_a_detail_body(app: FastAPI, index) -> None:
    response = TestClient(app).get(f"/kind/{index}")

    assert response.status_code == _STATUS[index]
    expected = (
        "Too many requests. Try again in 7 seconds."
        if KINDS[index] is TooManyRequestsError
        else "nope"
    )
    assert response.json() == {"detail": expected}


def test_too_many_requests_carries_retry_after() -> None:
    assert TooManyRequestsError(7).headers == {"Retry-After": "7"}


def test_the_retry_after_header_reaches_the_response(app: FastAPI) -> None:
    index = KINDS.index(TooManyRequestsError)
    response = TestClient(app).get(f"/kind/{index}")

    assert response.headers["Retry-After"] == "7"


def test_a_coded_conflict_renders_its_code_beside_the_detail(app: FastAPI) -> None:
    response = TestClient(app).get("/coded")

    assert response.status_code == 409
    assert response.json() == {"detail": "not yet", "code": "workflow_not_ready"}


def test_extras_render_after_detail_and_code(app: FastAPI) -> None:
    response = TestClient(app).get("/extra")

    assert list(response.json()) == ["detail", "code", "run_id", "current"]


def test_every_survivor_has_a_string_detail() -> None:
    run = SimpleNamespace(
        id=uuid.uuid4(),
        status=RunStatus.RUNNING,
        configfile=None,
        workflow="wf",
    )
    current = ReportResponse(
        id=uuid.uuid4(),
        name="R",
        slug="r",
        project_id=uuid.uuid4(),
        markdown="body",
        effective_role=ProjectRole.EDITOR,
        created_at=datetime(2024, 1, 1, tzinfo=UTC),
        updated_at=datetime(2024, 1, 1, tzinfo=UTC),
    )
    survivors = [
        WorkflowNotReadyError(),
        WorkflowReadyError(),
        RunInProgressError(run),
        ReportConflictError(current),
    ]

    for exc in survivors:
        assert isinstance(exc.body()["detail"], str)
        assert str(exc) == exc.detail
    assert "code" not in survivors[2].body()
    assert survivors[3].body() == {
        "detail": "The report changed since you opened it.",
        "code": "report_conflict",
        "report": current.model_dump(mode="json"),
    }


def test_the_error_code_has_exactly_the_nine_members() -> None:
    assert {c.name for c in ErrorCode} == {
        "ACCOUNT_PENDING",
        "ACCOUNT_DISABLED",
        "WORKFLOW_READY",
        "WORKFLOW_NOT_READY",
        "REPORT_CONFLICT",
        "OIDC_FAILED",
        "PROVISIONING_DISABLED",
        "EMAIL_CONFLICT",
        "FILE_FILLING",
        "SNAPSHOT_CONFLICT",
        "PUBLISH_PENDING",
        "BUDGET_EXHAUSTED",
    }


def test_the_base_refuses_to_be_raised() -> None:
    with pytest.raises(TypeError, match="raise a kind"):
        DomainError("x")


def test_a_kind_takes_no_status_code_keyword() -> None:
    with pytest.raises(TypeError):
        UnprocessableError("x", status_code=1)  # type: ignore[call-arg]


def _all_subclasses(cls: type) -> set[type]:
    found: set[type] = set()
    for sub in cls.__subclasses__():
        found.add(sub)
        found |= _all_subclasses(sub)
    return found


def _import_everything() -> None:
    for pkg_name in ("pypsa_app.backend", "pypsa_app.worker"):
        pkg = importlib.import_module(pkg_name)
        for info in pkgutil.walk_packages(pkg.__path__, f"{pkg_name}."):
            if info.name.startswith("pypsa_app.backend.alembic"):
                continue
            importlib.import_module(info.name)


def test_the_error_class_tree_is_the_ten_kinds_plus_the_survivors() -> None:
    _import_everything()
    classes = [
        c for c in _all_subclasses(DomainError) if c.__module__.startswith("pypsa_app.")
    ]

    assert "status_code" not in DomainError.__dict__
    survivors = set()
    for cls in classes:
        assert "status_code" not in inspect.signature(cls.__init__).parameters
        if cls.__module__ == "pypsa_app.backend.errors" and cls in KINDS:
            assert "status_code" in cls.__dict__
            assert cls.__bases__ == (DomainError,)
            continue
        survivors.add(cls.__name__)
        assert "status_code" not in cls.__dict__, cls
        assert len(cls.__bases__) == 1, cls
        assert cls.__bases__[0] in KINDS, cls
        assert "code" in cls.__dict__ or "extras" in cls.__dict__, cls
    assert survivors == {
        "WorkflowReadyError",
        "WorkflowNotReadyError",
        "RunInProgressError",
        "ReportConflictError",
        "AccountPendingError",
        "AccountDisabledError",
        "OIDCError",
        "ProvisioningDisabledError",
        "EmailConflictError",
        "RemoteFileError",
        "LiveRunError",
        "FillingFileError",
        "SnapshotConflictError",
        "PublishPendingError",
        "BudgetExhaustedError",
        "TooLargeFileError",
        "MissingFileError",
        "NoReportTargetError",
        "ReportNotFoundError",
    }


@pytest.mark.parametrize(
    ("exc", "code", "detail"),
    [
        (
            OIDCError("Could not reach it."),
            ErrorCode.OIDC_FAILED,
            "Could not reach it.",
        ),
        (
            ProvisioningDisabledError(),
            ErrorCode.PROVISIONING_DISABLED,
            "Sign-ups via SSO are disabled.",
        ),
        (
            EmailConflictError(),
            ErrorCode.EMAIL_CONFLICT,
            "An account with this email already exists.",
        ),
    ],
)
def test_oidc_errors_render_detail_and_code(
    exc: UnprocessableError, code: ErrorCode, detail: str
) -> None:
    assert exc.status_code == 422
    assert exc.body() == {"detail": detail, "code": code}
