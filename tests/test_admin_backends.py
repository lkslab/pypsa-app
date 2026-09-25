"""Admin backend management through HTTP, and the registry underneath it.

test_admin_authorization.py pins what unauthorized callers get; this covers what
an admin can do: list and inspect backends, and manage a backend's allowlist.
The registry unit tests cover the register/lookup/require contract the routes
and the run paths both lean on.
"""

import logging
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.models import BackendType, SnakedispatchBackend
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.services.runs.compute.http import HttpComputeBackend
from tests.helpers.users import add_user


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


def add_backend(db: Session, name: str = "local") -> SnakedispatchBackend:
    b = SnakedispatchBackend(
        name=name, type=BackendType.LAUNCHER, url=f"http://{name}.invalid"
    )
    db.add(b)
    db.commit()
    return b


# --- routes ---------------------------------------------------------------


def test_admin_lists_backends(app: FastAPI, db: Session) -> None:
    add_backend(db, "cluster")

    res = TestClient(app).get("/admin/backends")

    assert res.status_code == 200
    assert [b["name"] for b in res.json()] == ["cluster"]
    assert res.json()[0]["allowlist_user_ids"] == []


def test_admin_lists_backends_with_allowlist_ids(app: FastAPI, db: Session) -> None:
    backend = add_backend(db, "cluster")
    alice = add_user(db)

    res = TestClient(app).put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"user_ids": [str(alice.id)]},
    )
    assert res.status_code == 200

    listed = TestClient(app).get("/admin/backends")

    assert listed.status_code == 200
    [row] = listed.json()
    assert row["allowlist_user_ids"] == [str(alice.id)]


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


# --- allowlist --------------------------------------------------------------


def test_put_allowlist_sets_users_and_audits_added(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    bob = add_user(db)
    client = TestClient(app)

    with caplog.at_level(logging.INFO, logger="pypsa_app.backend.audit"):
        res = client.put(
            f"/admin/backends/{backend.id}/allowlist",
            json={"user_ids": [str(alice.id), str(bob.id)]},
        )

        assert res.status_code == 200
        assert set(res.json()["allowlist_user_ids"]) == {str(alice.id), str(bob.id)}

        [record] = [
            r for r in caplog.records if r.message == "backend.allowlist_changed"
        ]
        assert record.actor_id
        assert record.backend_id == str(backend.id)
        assert set(record.added.split(",")) == {str(alice.id), str(bob.id)}
        assert record.removed == ""


def test_put_allowlist_dropping_one_id_logs_it_removed(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    bob = add_user(db)
    client = TestClient(app)
    client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"user_ids": [str(alice.id), str(bob.id)]},
    )

    with caplog.at_level(logging.INFO, logger="pypsa_app.backend.audit"):
        caplog.clear()
        res = client.put(
            f"/admin/backends/{backend.id}/allowlist",
            json={"user_ids": [str(alice.id)]},
        )

        assert res.status_code == 200
        assert res.json()["allowlist_user_ids"] == [str(alice.id)]

        [record] = [
            r for r in caplog.records if r.message == "backend.allowlist_changed"
        ]
        assert record.added == ""
        assert record.removed == str(bob.id)
        caplog.clear()

        # Same set again: no change, nothing logged.
        same = client.put(
            f"/admin/backends/{backend.id}/allowlist",
            json={"user_ids": [str(alice.id)]},
        )

        assert same.status_code == 200
        assert not [
            r for r in caplog.records if r.message == "backend.allowlist_changed"
        ]


def test_put_allowlist_empty_clears_it(app: FastAPI, db: Session) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    client = TestClient(app)
    client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"user_ids": [str(alice.id)]},
    )

    res = client.put(f"/admin/backends/{backend.id}/allowlist", json={"user_ids": []})

    assert res.status_code == 200
    assert res.json()["allowlist_user_ids"] == []


def test_put_allowlist_unknown_user_is_404_and_unchanged(
    app: FastAPI, db: Session
) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    client = TestClient(app)
    client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"user_ids": [str(alice.id)]},
    )

    res = client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"user_ids": [str(alice.id), str(uuid.uuid4())]},
    )

    assert res.status_code == 404
    assert res.json()["detail"] == "User not found"

    unchanged = client.get(f"/admin/backends/{backend.id}")
    assert unchanged.json()["allowlist_user_ids"] == [str(alice.id)]


# --- registry unit --------------------------------------------------------


def test_registry_registers_and_returns_a_backend() -> None:
    registry = BackendRegistry()
    row = SnakedispatchBackend(
        id=uuid.uuid4(),
        name="local",
        type=BackendType.LAUNCHER,
        url="http://backend.invalid",
    )

    registry.register(row)

    assert isinstance(registry.get_backend(row.id), HttpComputeBackend)
    assert registry.get_name(row.id) == "local"


def test_registry_get_backend_is_none_for_unknown_or_none_id() -> None:
    registry = BackendRegistry()

    assert registry.get_backend(None) is None
    assert registry.get_backend(uuid.uuid4()) is None


def test_registry_require_backend_raises_503_when_missing() -> None:
    registry = BackendRegistry()

    with pytest.raises(ComputeError) as exc:
        registry.require_backend(uuid.uuid4())

    assert exc.value.status_code == 503
