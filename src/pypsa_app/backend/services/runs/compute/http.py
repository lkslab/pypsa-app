"""`HttpComputeBackend`: `ComputeBackend` over the launcher's six HTTP routes.

Mirrors `LocalComputeBackend`'s contract exactly (the shared suite in
`tests/test_compute_contract.py` pins that), just over `httpx` instead of an
in-process `ShellBackend`.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import httpx

from pypsa_app.backend.services.runs.compute import (
    CollectResult,
    ComputeError,
    JobNotFoundError,
    validate_workdir,
)
from snakedispatch.control import validate_job_id
from snakedispatch.models import HealthResponse, JobStatusResponse, TailResponse

if TYPE_CHECKING:
    from snakedispatch.control import Stream
    from snakedispatch.models import JobCreate

__all__ = ["HttpComputeBackend"]

DEFAULT_TIMEOUT = 30.0


def _validate_workdir(workdir: str) -> None:
    """`validate_workdir`, mapped to `ComputeError` so a bad workdir never
    even reaches the launcher: a 422 response from it would otherwise fall
    into `_request`'s own generic "any other >= 400" 502 mapping.
    """
    try:
        validate_workdir(workdir)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


def _validate_job_id(job_id: str) -> None:
    """`validate_job_id`, mapped to `ComputeError` for the same reason as
    `_validate_workdir`: a bad job id would otherwise round-trip to the
    launcher only to come back as a 422 that `_request` folds into 502.
    """
    try:
        validate_job_id(job_id)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


class HttpComputeBackend:
    """`ComputeBackend` that speaks the launcher's stateless HTTP API."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    @classmethod
    def from_url(cls, base_url: str) -> HttpComputeBackend:
        return cls(httpx.Client(base_url=base_url, timeout=DEFAULT_TIMEOUT))

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Send a request, errors already mapped to `ComputeError` subclasses."""
        try:
            response = self._client.request(method, path, json=json, params=params)
        except httpx.TimeoutException as exc:
            raise ComputeError(504, "Compute backend request timed out") from exc
        except httpx.TransportError as exc:
            raise ComputeError(503, "Compute backend is unreachable") from exc

        if response.status_code == HTTPStatus.NOT_FOUND:
            raise JobNotFoundError(404, "Job not found on compute backend")
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            detail = response.text[:500]
            raise ComputeError(502, f"Compute backend error: {detail}")

        return response

    def create(self, job_id: str, spec: JobCreate) -> JobStatusResponse:
        _validate_job_id(job_id)
        response = self._request(
            "PUT", f"/jobs/{job_id}", json=spec.model_dump(mode="json")
        )
        return JobStatusResponse.model_validate(response.json())

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        _validate_workdir(workdir)
        response = self._request("GET", f"/jobs/{job_id}", params={"workdir": workdir})
        return JobStatusResponse.model_validate(response.json())

    def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        _validate_workdir(workdir)
        response = self._request(
            "GET",
            f"/jobs/{job_id}/tail/{stream}",
            params={"workdir": workdir, "offset": offset, "limit": limit},
        )
        return TailResponse.model_validate(response.json())

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        _validate_workdir(workdir)
        response = self._request(
            "POST", f"/jobs/{job_id}/cancel", params={"workdir": workdir}
        )
        return JobStatusResponse.model_validate(response.json())

    def delete(self, job_id: str, workdir: str) -> None:
        _validate_workdir(workdir)
        self._request("DELETE", f"/jobs/{job_id}", params={"workdir": workdir})

    def health(self) -> HealthResponse | None:
        """The launcher's health payload, or `None` if it could not be read.

        `GET /health` answers 200 (ok) or 503 (degraded) with the same
        `HealthResponse` body either way, so both are parsed the same way. A
        transport error or an unparsable body means the backend cannot be
        evaluated at all, never raised as an error.
        """
        try:
            response = self._client.get("/health")
        except httpx.HTTPError:
            return None
        try:
            return HealthResponse.model_validate(response.json())
        except ValueError:
            return None

    def collect(
        self,
        job_id: str,  # noqa: ARG002 matches ComputeBackend interface
        workdir: str,  # noqa: ARG002 matches ComputeBackend interface
        pull: list[str] | None,  # noqa: ARG002 matches ComputeBackend interface
    ) -> CollectResult:
        """A launcher's run already executes at the hub, nothing to pull."""
        return CollectResult()
