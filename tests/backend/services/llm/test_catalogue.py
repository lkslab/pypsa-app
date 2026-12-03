"""The catalogue's bootstrap refusal row and the base URL reset."""

from datetime import datetime

from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentCatalogueState, AgentModel
from pypsa_app.backend.schemas.settings import AgentBootstrapRefusal
from pypsa_app.backend.services.llm import catalogue


def _refusal() -> AgentBootstrapRefusal:
    return AgentBootstrapRefusal(
        message="no access",
        checked_at=datetime(2026, 1, 2, 3, 4, 5),  # noqa: DTZ001
    )


def test_a_stored_refusal_round_trips_through_the_state_row(db: Session) -> None:
    assert catalogue._stored_refusal(db) is None

    catalogue._store_refusal(db, _refusal())
    db.commit()
    assert catalogue._stored_refusal(db) == _refusal()
    row = db.get(AgentCatalogueState, 1)
    assert row is not None
    assert row.bootstrap_refusal_message == "no access"

    catalogue._store_refusal(db, None)
    db.commit()
    assert catalogue._stored_refusal(db) is None
    db.refresh(row)
    assert row.bootstrap_refusal_message is None
    assert row.bootstrap_refusal_checked_at is None


def test_reset_for_base_url_wipes_models_and_the_refusal_on_a_change(
    db: Session,
) -> None:
    db.add(AgentModel(id="m1", is_default=True))
    catalogue._store_refusal(db, _refusal())
    db.commit()

    catalogue.reset_for_base_url(db, "http://a/v1", "http://b/v1")
    db.commit()

    assert db.query(AgentModel).count() == 0
    assert catalogue._stored_refusal(db) is None


def test_reset_for_base_url_ignores_a_trailing_slash_difference(db: Session) -> None:
    db.add(AgentModel(id="m1", is_default=True))
    catalogue._store_refusal(db, _refusal())
    db.commit()

    catalogue.reset_for_base_url(db, "http://a/v1/", "http://a/v1")
    db.commit()

    assert db.query(AgentModel).count() == 1
    assert catalogue._stored_refusal(db) == _refusal()
