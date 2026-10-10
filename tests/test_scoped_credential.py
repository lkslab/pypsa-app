"""Scoped credential signing and the deny-by-default route gate."""

import uuid
from typing import Annotated, Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.auth.authenticate as authenticate_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.deps import credential_scope
from pypsa_app.backend.api.routes.admin.users import router as admin_users_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.auth.credentials import (
    SCOPED_CREDENTIAL_ROUTE,
    _serializer,
    mint_scoped_credential,
    verify_scoped_credential,
)
from pypsa_app.backend.models import UserRole
from pypsa_app.backend.settings import SESSION_COOKIE_NAME
from tests.helpers.users import (
    add_project,
    add_user,
    admin_user,
    bearer_identity,
    credential_headers,
)


@pytest.fixture(autouse=True)
def _secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "test-secret")


def test_roundtrip() -> None:
    user_id, project_id, turn_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    data = verify_scoped_credential(
        mint_scoped_credential(user_id, project_id, turn_id)
    )
    assert data is not None
    assert (data.user_id, data.project_id, data.turn_id) == (
        user_id,
        project_id,
        turn_id,
    )


def test_tampered_credential_rejected() -> None:
    token = mint_scoped_credential(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    assert verify_scoped_credential(token[:-2] + "xx") is None


def test_expired_credential_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    token = mint_scoped_credential(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    monkeypatch.setattr(settings_module.settings, "agent_turn_timeout", -61)
    assert verify_scoped_credential(token) is None


def test_wrong_secret_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    token = mint_scoped_credential(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "other")
    assert verify_scoped_credential(token) is None


def test_malformed_payload_rejected() -> None:
    assert verify_scoped_credential(_serializer().dumps(["not", "a", "dict"])) is None
    assert verify_scoped_credential(_serializer().dumps({"user_id": "x"})) is None


def test_the_marker_shows_up_in_openapi() -> None:
    app = FastAPI()

    @app.get("/marked", openapi_extra=SCOPED_CREDENTIAL_ROUTE)
    def marked() -> dict[str, Any]:
        return {}

    schema = app.openapi()
    assert schema["paths"]["/marked"]["get"]["x-scoped-credential"] is True


def test_credential_scope_is_none_without_a_credential(app_factory) -> None:
    app = app_factory()

    @app.get("/scope")
    def scope(
        s: Annotated[uuid.UUID | None, Depends(credential_scope)],
    ) -> dict[str, Any]:
        return {"scope": s}

    assert TestClient(app).get("/scope").json() == {"scope": None}


# --- the gate, through real bearer resolution ---------------------------------

_REFUSED = "This credential is scoped to one project and cannot call this route"


@pytest.fixture
def app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    app = app_factory((projects_router, "/projects"), (admin_users_router, "/admin"))
    bearer_identity(app, monkeypatch)
    return app


def test_a_bearer_on_a_marked_route_answers_200(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)

    res = TestClient(app).get(
        f"/projects/{project.id}/workflow", headers=credential_headers(owner, project)
    )

    assert res.status_code == 200, res.text


def test_a_bearer_on_an_unmarked_route_answers_403(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)

    res = TestClient(app).get("/projects/", headers=credential_headers(owner, project))

    assert res.status_code == 403
    assert res.json()["detail"] == _REFUSED


def test_a_bearer_on_an_admin_route_answers_403(app: FastAPI, db: Session) -> None:
    admin = add_user(db, role=UserRole.ADMIN)
    project = add_project(db, admin)

    res = TestClient(app).get(
        "/admin/users", headers=credential_headers(admin, project)
    )

    assert res.status_code == 403
    assert res.json()["detail"] == _REFUSED


def test_a_credential_for_another_project_answers_404(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    mine = add_project(db, owner)
    other = add_project(db, owner)

    res = TestClient(app).get(
        f"/projects/{other.id}/workflow", headers=credential_headers(owner, mine)
    )

    assert res.status_code == 404


def test_an_invalid_bearer_answers_401(app: FastAPI, db: Session) -> None:
    res = TestClient(app).get(
        "/projects/", headers={"Authorization": "Bearer not-a-credential"}
    )

    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid credential"


def test_an_invalid_bearer_never_falls_back_to_a_session_cookie(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)

    class _Store:
        def get_user_id(self, session_id: str) -> uuid.UUID:
            return user.id

        def touch(self, session_id: str) -> None:
            return None

    monkeypatch.setattr(authenticate_module, "get_session_store", _Store)
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, "sid")

    assert client.get("/projects/").status_code == 200
    res = client.get("/projects/", headers={"Authorization": "Bearer bogus"})

    assert res.status_code == 401


def test_an_invalid_bearer_never_falls_back_to_the_system_user(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    system = admin_user(db)
    monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: system)
    client = TestClient(app)

    assert client.get("/projects/").status_code == 200
    res = client.get("/projects/", headers={"Authorization": "Bearer bogus"})

    assert res.status_code == 401


def test_a_scoped_credential_is_scoped_in_auth_disabled_mode_too(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    system = admin_user(db)
    project = add_project(db, system)
    monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: system)

    res = TestClient(app).get("/projects/", headers=credential_headers(system, project))

    assert res.status_code == 403
