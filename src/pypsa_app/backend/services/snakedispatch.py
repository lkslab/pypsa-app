"""HTTP client for the Snakedispatch launcher's stateless job API.

The launcher keeps no state of its own outside a run's control directory
(``<workdir>/.pypsa-app/runs/<job_id>``), so every method past ``create_job``
takes the same ``workdir`` the job was created with, since there is no
server-side lookup from job id alone. See ``src/snakedispatch/routes.py``
for the six routes this mirrors.
"""

from __future__ import annotations

import time
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast

import httpx

from pypsa_app.backend.errors import DomainError

if TYPE_CHECKING:
    from collections.abc import Iterator

DEFAULT_TIMEOUT = 30.0


class SnakedispatchError(DomainError):
    """Error communicating with the Snakedispatch launcher."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


class SnakedispatchClient:
    """Talks to one Snakedispatch launcher over HTTP using httpx."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> httpx.Response:
        """Send a request and return the raw response, errors already mapped."""
        url = f"{self.base_url}{path}"
        try:
            response = httpx.request(
                method, url, json=json, params=params, timeout=timeout
            )
        except httpx.TimeoutException as e:
            raise SnakedispatchError(504, "Snakedispatch request timed out") from e
        except httpx.TransportError as e:
            raise SnakedispatchError(503, "Snakedispatch backend is unreachable") from e

        if response.status_code == HTTPStatus.NOT_FOUND:
            raise SnakedispatchError(
                HTTPStatus.NOT_FOUND, "Job not found on Snakedispatch"
            )
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            detail = response.text[:500]
            raise SnakedispatchError(502, f"Snakedispatch error: {detail}")

        return response

    def health_check(self) -> dict[str, Any]:
        return cast("dict[str, Any]", self._request("GET", "/health").json())

    def create_job(self, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """PUT the job's launch parameters, idempotent (201 fresh, 200 existed)."""
        response = self._request("PUT", f"/jobs/{job_id}", json=payload)
        return cast("dict[str, Any]", response.json())

    def get_job(self, job_id: str, workdir: str) -> dict[str, Any]:
        response = self._request("GET", f"/jobs/{job_id}", params={"workdir": workdir})
        return cast("dict[str, Any]", response.json())

    def tail(
        self, job_id: str, workdir: str, stream: str, offset: int
    ) -> dict[str, Any]:
        response = self._request(
            "GET",
            f"/jobs/{job_id}/tail/{stream}",
            params={"workdir": workdir, "offset": offset},
        )
        return cast("dict[str, Any]", response.json())

    def cancel_job(self, job_id: str, workdir: str) -> dict[str, Any]:
        response = self._request(
            "POST", f"/jobs/{job_id}/cancel", params={"workdir": workdir}
        )
        return cast("dict[str, Any]", response.json())

    def delete_job(self, job_id: str, workdir: str) -> None:
        self._request("DELETE", f"/jobs/{job_id}", params={"workdir": workdir})

    def iter_console_lines(
        self, job_id: str, workdir: str, *, poll_interval: float = 0.5
    ) -> Iterator[str]:
        """Yield the job's console output line by line, following it live.

        Loops ``tail("console", offset)``, yielding each line of ``data``
        (newline stripped) and advancing ``offset`` to ``next_offset``. Stops
        once a chunk comes back both empty and ``exited``. An empty,
        not-yet-exited chunk sleeps ``poll_interval`` before polling again.
        A caller that wants a finished run's whole log just iterates this to
        exhaustion.
        """
        offset = 0
        while True:
            chunk = self.tail(job_id, workdir, "console", offset)
            data = chunk["data"]
            offset = chunk["next_offset"]
            if data:
                yield from data.splitlines()
            elif chunk["exited"]:
                return
            else:
                time.sleep(poll_interval)
