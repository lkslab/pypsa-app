"""Scoped credentials: one signed token binding a user, a project and a job.

The app mints one per agent job and the agent sends it as a Bearer token. The
``kind`` names the job (a turn or a report cell run), and a route's marker names
the one kind it admits.
"""

from datetime import UTC, datetime
from typing import Literal, NamedTuple, get_args
from uuid import UUID

from itsdangerous import BadSignature, URLSafeTimedSerializer
from starlette.requests import Request

from pypsa_app.backend.settings import settings

CredentialKind = Literal["turn", "report_run"]

SCOPED_CREDENTIAL_ROUTE: dict[str, str] = {"x-scoped-credential": "turn"}
"""A route's ``openapi_extra`` opt-in to turn credentials."""

REPORT_RUN_CREDENTIAL_ROUTE: dict[str, str] = {"x-scoped-credential": "report_run"}
"""A route's ``openapi_extra`` opt-in to report-run credentials."""


class ScopedCredential(NamedTuple):
    user_id: UUID
    project_id: UUID
    job_id: UUID
    kind: CredentialKind


def _serializer() -> URLSafeTimedSerializer:
    if not settings.agent_service_secret:
        msg = "agent_service_secret is not configured"
        raise RuntimeError(msg)
    return URLSafeTimedSerializer(
        settings.agent_service_secret, salt="scoped-credential"
    )


def mint_scoped_credential(
    user_id: UUID,
    project_id: UUID,
    job_id: UUID,
    *,
    kind: CredentialKind,
) -> str:
    return _serializer().dumps(
        {
            "user_id": str(user_id),
            "project_id": str(project_id),
            "job_id": str(job_id),
            "kind": kind,
        }
    )


def _max_age(kind: CredentialKind) -> int:
    if kind == "report_run":
        return settings.report_run_job_timeout + 60
    return settings.agent_turn_timeout + 60


def verify_scoped_credential(token: str) -> ScopedCredential | None:
    """Return the credential, or None for anything invalid or expired."""
    if not settings.agent_service_secret:
        return None
    try:
        data, issued_at = _serializer().loads(token, return_timestamp=True)
        kind = data["kind"]
        if kind not in get_args(CredentialKind):
            return None
        if (datetime.now(UTC) - issued_at).total_seconds() > _max_age(kind):
            return None
        return ScopedCredential(
            UUID(data["user_id"]),
            UUID(data["project_id"]),
            UUID(data["job_id"]),
            kind,
        )
    except (BadSignature, KeyError, ValueError, TypeError):
        return None


def request_credential_scope(request: Request) -> UUID | None:
    """The credential's project id, or None for a cookie or auth-disabled caller."""
    credential: ScopedCredential | None = getattr(request.state, "credential", None)
    return credential.project_id if credential is not None else None
