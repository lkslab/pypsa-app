"""The instance-wide assistant connection and its curated model catalogue.

One connection (a base URL and an optional key, saved value over env) backs
every user's assistant. `allowed_models` is the single source `capability`,
`/version`, session validation and the turn payload read for which model ids
a turn may use, and the settings routes are thin adapters over the functions
here.

The catalogue is the `agent_models` table, one row per *enabled* model, with
a partial unique index enforcing at most one `is_default` row. A disabled
model has no row. The live `GET {base_url}/models` fetch is cached per
(base_url, api_key) for `_DISCOVERY_TTL_SECONDS`, including failures, so
capability checks and turn starts do not hit the network per request.
"""

import logging
import time
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_DISCOVERY_TTL_SECONDS = 300.0

# One fetched model id with its optional context length, in the endpoint's
# own order.
_FetchedModel = tuple[str, int | None]
# A successful fetch's ids, or None paired with a client-facing error string.
_FetchResult = tuple[list[_FetchedModel] | None, str | None]

# Per (base_url, api_key), the monotonic fetch time and its result, success
# or failure alike, so a failing endpoint is not retried every request.
_discovery_cache: dict[tuple[str, str | None], tuple[float, _FetchResult]] = {}


@dataclass(frozen=True)
class Connection:
    base_url: str
    api_key: str | None


@dataclass(frozen=True)
class ModelEntry:
    id: str
    context_length: int | None
    enabled: bool
    default: bool
    available: bool


@dataclass(frozen=True)
class ModelsView:
    models: list[ModelEntry]
    error: str | None


class ModelCurationError(DomainError):
    """Raised when a curation edit would violate the one-default invariant or
    enable a model the endpoint does not currently offer."""

    status_code = 422


def _resolved_base_url(db: Session) -> str:
    saved = runtime_settings.get_value(db, runtime_settings.KEY_BASE_URL)
    return saved if saved is not None else settings.agent_llm_base_url


def _resolved_api_key(db: Session) -> str | None:
    saved = runtime_settings.get_value(db, runtime_settings.KEY_API_KEY)
    return saved if saved is not None else settings.agent_llm_api_key


def resolve_connection(db: Session) -> Connection | None:
    """The connection a turn or a fetch would use, or None when unconfigured.

    A connection resolves when a key resolves (saved or env), or a base URL
    is saved, or ``agent_llm_base_url`` was explicitly set through env (a
    keyless local endpoint, e.g. Ollama, configured with no key at all).
    """
    api_key = _resolved_api_key(db)
    saved_base_url = runtime_settings.get_value(db, runtime_settings.KEY_BASE_URL)
    resolves = (
        api_key is not None
        or saved_base_url is not None
        or "agent_llm_base_url" in settings.model_fields_set
    )
    if not resolves:
        return None
    return Connection(base_url=_resolved_base_url(db), api_key=api_key)


def connection_settings(db: Session) -> tuple[str, bool, bool]:
    """(base_url, has_api_key, configured) for the settings GET response."""
    base_url = _resolved_base_url(db)
    has_api_key = _resolved_api_key(db) is not None
    configured = bool(allowed_models(db))
    return base_url, has_api_key, configured


def save_connection(db: Session, updates: dict[str, str | None]) -> None:
    """Apply the given overrides, keys absent from `updates` stay untouched.

    A None or blank value clears that override back to env. When the
    resolved base URL changes (ignoring a trailing slash), every curated
    model is dropped, since an enabled set only ever describes one provider.
    The setting writes and that wipe land in one commit, so a mid-way
    failure cannot save the new URL while leaving the old provider's rows
    (or vice versa).
    """
    before = _resolved_base_url(db).rstrip("/")
    if "base_url" in updates:
        runtime_settings.set_value(
            db, runtime_settings.KEY_BASE_URL, updates["base_url"], commit=False
        )
    if "api_key" in updates:
        runtime_settings.set_value(
            db, runtime_settings.KEY_API_KEY, updates["api_key"], commit=False
        )
    after = _resolved_base_url(db).rstrip("/")
    if before != after:
        db.query(AgentModel).delete()
    db.commit()


def _fetch_models(base_url: str, api_key: str | None, *, refresh: bool) -> _FetchResult:
    """The endpoint's model ids and context lengths, cached with failures.

    A refresh bypasses and overwrites the cache. Otherwise a cache hit inside
    the TTL, success or failure, is returned with no network call.
    """
    cache_key = (base_url, api_key)
    now = time.monotonic()
    if not refresh:
        cached = _discovery_cache.get(cache_key)
        if cached is not None and now - cached[0] < _DISCOVERY_TTL_SECONDS:
            return cached[1]

    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    result: _FetchResult
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json().get("data", [])
        models: list[_FetchedModel] = []
        for entry in data:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            context_length = entry.get("context_length")
            models.append(
                (
                    entry["id"],
                    context_length if isinstance(context_length, int) else None,
                )
            )
        result = (models, None)
    except Exception as exc:
        logger.warning("Could not list models from %s", url, exc_info=True)
        if isinstance(exc, httpx.HTTPStatusError):
            label = str(exc.response.status_code)
        else:
            label = type(exc).__name__
        result = (None, f"Could not list models from the endpoint: {label}")

    _discovery_cache[cache_key] = (now, result)
    return result


def _bootstrap(db: Session, fetched: list[_FetchedModel] | None) -> None:
    """Seed the first fetched id as the default when the table is empty.

    Idempotent under concurrency, a race with another bootstrap loses its
    insert to the partial unique index and is silently ignored.
    """
    if not fetched:
        return
    if db.query(AgentModel).first() is not None:
        return
    db.add(AgentModel(id=fetched[0][0], is_default=True))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def _fetch_and_bootstrap(
    db: Session, connection: Connection, *, refresh: bool
) -> _FetchResult:
    fetched, error = _fetch_models(
        connection.base_url, connection.api_key, refresh=refresh
    )
    _bootstrap(db, fetched)
    return fetched, error


def list_models(db: Session, *, refresh: bool = False) -> ModelsView:
    """Every fetched model merged with the curated rows.

    No connection resolves to an empty list with no error, since there is
    nothing to report on. Otherwise every fetched model appears in fetch
    order (enabled iff it has a row), then any enabled row the fetch did not
    return, marked unavailable.
    """
    connection = resolve_connection(db)
    if connection is None:
        return ModelsView(models=[], error=None)

    fetched, error = _fetch_and_bootstrap(db, connection, refresh=refresh)
    rows = {row.id: row for row in db.query(AgentModel).order_by(AgentModel.id).all()}

    entries: list[ModelEntry] = []
    if fetched is not None:
        seen: set[str] = set()
        for model_id, context_length in fetched:
            seen.add(model_id)
            row = rows.get(model_id)
            entries.append(
                ModelEntry(
                    id=model_id,
                    context_length=context_length,
                    enabled=row is not None,
                    default=row is not None and row.is_default,
                    available=True,
                )
            )
        for model_id, row in rows.items():
            if model_id not in seen:
                entries.append(
                    ModelEntry(
                        id=model_id,
                        context_length=None,
                        enabled=True,
                        default=row.is_default,
                        available=False,
                    )
                )
    else:
        # A failed fetch leaves availability unknown, so every curated row
        # keeps working rather than silently dropping out of the picker.
        for model_id, row in rows.items():
            entries.append(
                ModelEntry(
                    id=model_id,
                    context_length=None,
                    enabled=True,
                    default=row.is_default,
                    available=True,
                )
            )

    return ModelsView(models=entries, error=error)


def update_model(
    db: Session, model_id: str, *, enabled: bool | None, default: bool | None
) -> ModelsView:
    """Apply one curation edit and return the resulting catalogue view.

    `default=True` implies enabling, refused with `ModelCurationError` for an
    id the last successful fetch did not return (or when the fetch failed).
    `enabled=False` on the default row is refused the same way, disabling
    any other row (available or not) deletes it. A no-op edit (already
    enabled, missing row, or `default=False` alone) leaves the table as-is.
    """
    not_offered_msg = "Model is not offered by the endpoint"
    still_default_msg = "Star another model before disabling the default"

    connection = resolve_connection(db)
    fetched: list[_FetchedModel] | None = None
    if connection is not None:
        fetched, _error = _fetch_and_bootstrap(db, connection, refresh=False)
    offered = fetched is not None and any(model_id == fid for fid, _ in fetched)

    row = db.get(AgentModel, model_id)

    if default is True:
        if not offered:
            raise ModelCurationError(not_offered_msg)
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
        db.commit()
    elif enabled is True:
        if row is None:
            if not offered:
                raise ModelCurationError(not_offered_msg)
            # Reaching here means `offered` fetched successfully, so
            # `_fetch_and_bootstrap` has already seeded the table if it was
            # empty: this row is never the first.
            db.add(AgentModel(id=model_id))
            db.commit()
        # Already enabled, a no-op.
    elif enabled is False:
        if row is not None:
            if row.is_default:
                raise ModelCurationError(still_default_msg)
            db.delete(row)
            db.commit()
    # default=False alone (or both flags absent) moves nothing, the default
    # only ever changes by starring another model.

    return list_models(db)


def allowed_models(db: Session) -> list[str]:
    """Enabled and available model ids, default first, rest by id.

    No connection resolves to an empty list. Otherwise bootstraps a fresh
    table from the first fetched id before reading it.
    """
    connection = resolve_connection(db)
    if connection is None:
        return []

    fetched, _error = _fetch_and_bootstrap(db, connection, refresh=False)
    rows = db.query(AgentModel).order_by(AgentModel.id).all()
    if fetched is None:
        available_ids = {row.id for row in rows}
    else:
        fetched_ids = {fid for fid, _ in fetched}
        available_ids = {row.id for row in rows if row.id in fetched_ids}

    default_id = next((row.id for row in rows if row.is_default), None)
    rest = sorted(i for i in available_ids if i != default_id)
    if default_id is not None and default_id in available_ids:
        return [default_id, *rest]
    return rest
