"""The curated model catalogue, one `agent_models` row per enabled model.

The rows are the allowlist, and at most one has `is_default`. Reads never touch the
network, only `sync` fetches `/models`.
"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentCatalogueState, AgentModel
from pypsa_app.backend.schemas.settings import (
    AgentBootstrapRefusal,
    AgentModelEntry,
    AgentModelsResponse,
)
from pypsa_app.backend.services.llm.probe import (
    Connection,
    FetchedModel,
    ProbeResult,
    list_endpoint_models,
    probe_model,
)

# A fetch's (models, error label, HTTP status), as `list_endpoint_models` returns.
EndpointFetch = tuple[list[FetchedModel] | None, str | None, int | None]


def _rows(db: Session) -> list[AgentModel]:
    """Every enabled row, default first, rest by id."""
    rows = db.query(AgentModel).order_by(AgentModel.id).all()
    return sorted(rows, key=lambda row: not row.is_default)


def allowed_models(db: Session) -> list[str]:
    """Every enabled model id, default first, rest by id. Rows only."""
    return [row.id for row in _rows(db)]


def validated_model(db: Session, model: str | None) -> str | None:
    """``model`` unchanged when it is unset or on the allowed list, else 422."""
    if model is not None and model not in allowed_models(db):
        msg = "Model is not in the allowed list"
        raise UnprocessableError(msg)
    return model


def _apply_probe(row: AgentModel, result: ProbeResult) -> None:
    row.probe_status = "ok" if result.ok else "refused"
    row.probe_message = result.message
    row.probe_checked_at = result.checked_at


def _reprobe_default(db: Session, connection: Connection) -> None:
    """Probe the starred row and store the result, a no-op without one."""
    row = db.scalar(select(AgentModel).where(AgentModel.is_default.is_(True)))
    if row is None:
        return
    _apply_probe(row, probe_model(connection, row.id))
    db.commit()


def _state_row(db: Session) -> AgentCatalogueState | None:
    return db.get(AgentCatalogueState, 1)


def _stored_refusal(db: Session) -> AgentBootstrapRefusal | None:
    row = _state_row(db)
    if (
        row is None
        or row.bootstrap_refusal_message is None
        or row.bootstrap_refusal_checked_at is None
    ):
        return None
    return AgentBootstrapRefusal(
        message=row.bootstrap_refusal_message,
        checked_at=row.bootstrap_refusal_checked_at,
    )


def _store_refusal(db: Session, refusal: AgentBootstrapRefusal | None) -> None:
    """Upsert the state row, flushing without a commit. None clears the refusal."""
    row = _state_row(db)
    if row is None:
        if refusal is None:
            return
        row = AgentCatalogueState(id=1)
        db.add(row)
    row.bootstrap_refusal_message = None if refusal is None else refusal.message
    row.bootstrap_refusal_checked_at = None if refusal is None else refusal.checked_at
    db.flush()


def reset_for_base_url(db: Session, old: str | None, new: str | None) -> None:
    """Drop every curated model and the stored refusal when the base URL changed.

    A trailing slash alone is no change. Flushes, never commits.
    """
    if (old or "").rstrip("/") == (new or "").rstrip("/"):
        return
    db.query(AgentModel).delete()
    _store_refusal(db, None)
    db.flush()


def _bootstrap(
    db: Session, connection: Connection, fetched: list[FetchedModel] | None
) -> None:
    """Seed the first fetched id as the default if it probes ok, only while the table is
    empty."""
    if not fetched:
        return
    if db.query(AgentModel).first() is not None:
        return
    candidate = fetched[0][0]
    result = probe_model(connection, candidate)
    try:
        if result.ok:
            row = AgentModel(id=candidate, is_default=True)
            _apply_probe(row, result)
            db.add(row)
            _store_refusal(db, None)
        else:
            if result.message is None:
                msg = "A refused probe must carry a message"
                raise RuntimeError(msg)
            _store_refusal(
                db,
                AgentBootstrapRefusal(
                    message=result.message, checked_at=result.checked_at
                ),
            )
        db.commit()
    except IntegrityError:
        db.rollback()


def _error_text(label: str | None, status: int | None) -> str:
    shown = str(status) if status is not None else label
    return f"Could not list models from the endpoint: {shown}"


def sync(
    db: Session, connection: Connection, *, fetch: EndpointFetch | None = None
) -> tuple[list[FetchedModel] | None, str | None]:
    """Re-probe the starred row and bootstrap if empty, reusing the caller's `fetch`.

    Returns the fetched ids, or None with a client-facing error.
    """
    models, label, status = (
        fetch if fetch is not None else list_endpoint_models(connection)
    )
    _reprobe_default(db, connection)
    _bootstrap(db, connection, models)
    if models is None:
        return None, _error_text(label, status)
    return models, None


def _entry(
    row: AgentModel, *, context_length: int | None, available: bool
) -> AgentModelEntry:
    return AgentModelEntry(
        id=row.id,
        context_length=context_length,
        enabled=True,
        default=row.is_default,
        available=available,
        probe_status=row.probe_status,
        probe_message=row.probe_message,
        probe_checked_at=row.probe_checked_at,
    )


def list_models(
    db: Session, connection: Connection | None, *, refresh: bool
) -> AgentModelsResponse:
    """The curated rows, merged with the endpoint's list on `refresh`, with no network
    call otherwise."""
    fetched: list[FetchedModel] | None = None
    error: str | None = None
    if refresh:
        if connection is None:
            return AgentModelsResponse(models=[], bootstrap_refusal=None, error=None)
        fetched, error = sync(db, connection)

    rows = {row.id: row for row in _rows(db)}
    table_empty = not rows
    entries: list[AgentModelEntry] = []
    if fetched is not None:
        for model_id, context_length in fetched:
            row = rows.pop(model_id, None)
            if row is not None:
                entries.append(
                    _entry(row, context_length=context_length, available=True)
                )
            else:
                entries.append(
                    AgentModelEntry(
                        id=model_id,
                        context_length=context_length,
                        enabled=False,
                        default=False,
                        available=True,
                        probe_status=None,
                        probe_message=None,
                        probe_checked_at=None,
                    )
                )
        entries.extend(
            _entry(row, context_length=None, available=False) for row in rows.values()
        )
    else:
        entries = [
            _entry(row, context_length=None, available=True) for row in rows.values()
        ]

    refusal = _stored_refusal(db) if table_empty else None
    return AgentModelsResponse(models=entries, bootstrap_refusal=refusal, error=error)


def update_model(
    db: Session,
    connection: Connection | None,
    model_id: str,
    *,
    enabled: bool | None,
    default: bool | None,
) -> AgentModelsResponse:
    """Apply one curation edit and return the catalogue view.

    `default=True` implies enabling and probes the id, a refused probe still saves.
    Disabling the default row raises `UnprocessableError`. Never fetches the endpoint's
    list.
    """
    still_default_msg = "Star another model before disabling the default"
    row = db.get(AgentModel, model_id)

    if default is True:
        # Probe before any write so no transaction waits on the network.
        result = probe_model(connection, model_id) if connection else None
        if row is None:
            row = AgentModel(id=model_id)
            db.add(row)
        current_default = db.scalar(
            select(AgentModel).where(AgentModel.is_default.is_(True))
        )
        if current_default is not None and current_default.id != model_id:
            current_default.is_default = False
            db.flush()
        row.is_default = True
        if result is not None:
            _apply_probe(row, result)
        _store_refusal(db, None)
        db.commit()
    elif enabled is True:
        if row is None:
            # The first row must be the default, or the table has none.
            first = db.query(AgentModel).first() is None
            new_row = AgentModel(id=model_id, is_default=first)
            if first and connection is not None:
                _apply_probe(new_row, probe_model(connection, model_id))
            if first:
                _store_refusal(db, None)
            db.add(new_row)
            db.commit()
        # Already enabled, a no-op.
    elif enabled is False:
        if row is not None:
            if row.is_default:
                raise UnprocessableError(still_default_msg)
            db.delete(row)
            db.commit()
    # default=False alone moves nothing, the default
    # only ever changes by starring another model.

    return list_models(db, connection, refresh=False)
