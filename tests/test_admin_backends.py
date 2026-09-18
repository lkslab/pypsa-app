"""Admin backend management through HTTP, and the registry underneath it.

test_admin_authorization.py pins what unauthorized callers get; this covers what
an admin can do: list and inspect backends. Allowlist management is Task 6.
The registry unit tests cover the register/lookup/require contract the routes
and the run paths both lean on.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.models import SnakedispatchBackend
from pypsa_app.backend.services.backend_registry import BackendRegistry
from pypsa_app.backend.services.compute import ComputeError
from pypsa_app.backend.services.compute.http import HttpComputeBackend


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


def add_backend(db: Session, name: str = "local") -> SnakedispatchBackend:
    b = SnakedispatchBackend(name=name, url=f"http://{name}.invalid")
    db.add(b)
    db.commit()
    return b


# --- routes ---------------------------------------------------------------


def test_admin_lists_backends(app: FastAPI, db: Session) -> None:
    add_backend(db, "cluster")

    res = TestClient(app).get("/admin/backends")

    assert res.status_code == 200
    assert [b["name"] for b in res.json()] == ["cluster"]


def test_admin_reads_backend_detail_with_url(app: FastAPI, db: Session) -> None:
    backend = add_backend(db)

    res = TestClient(app).get(f"/admin/backends/{backend.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "local"
    assert body["url"] == "http://local.invalid"


def test_unknown_backend_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).get(f"/admin/backends/{uuid.uuid4()}")

    assert res.status_code == 404


# --- registry unit --------------------------------------------------------


def test_registry_registers_and_returns_a_backend() -> None:
    registry = BackendRegistry()
    backend_id = uuid.uuid4()

    registry.register(backend_id, "local", "http://backend.invalid")

    assert isinstance(registry.get_backend(backend_id), HttpComputeBackend)
    assert registry.get_name(backend_id) == "local"


def test_registry_get_backend_is_none_for_unknown_or_none_id() -> None:
    registry = BackendRegistry()

    assert registry.get_backend(None) is None
    assert registry.get_backend(uuid.uuid4()) is None


def test_registry_require_backend_raises_503_when_missing() -> None:
    registry = BackendRegistry()

    with pytest.raises(ComputeError) as exc:
        registry.require_backend(uuid.uuid4())

    assert exc.value.status_code == 503
