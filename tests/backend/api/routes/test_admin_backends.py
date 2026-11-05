"""Admin backend management through HTTP.

test_admin_authorization.py pins what unauthorized callers get; this covers what
an admin can do: list and inspect backends, and manage a backend's allowlist.
"""

import logging
import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from tests.support.users import add_user


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


def add_backend(db: Session, name: str = "local") -> ComputeBackendRow:
    b = ComputeBackendRow(name=name, type=BackendType.SLURM_SSH)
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


def test_admin_reads_backend_detail(app: FastAPI, db: Session) -> None:
    backend = add_backend(db)

    res = TestClient(app).get(f"/admin/backends/{backend.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "local"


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

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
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

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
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
