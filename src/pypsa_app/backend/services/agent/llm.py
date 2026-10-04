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

The fetched list is no authority on what the endpoint serves, so the curated
table is the allowlist and an enabled id the fetch does not return stays
allowed (shown unlisted). What the endpoint will actually answer is learned
by a probe, one minimal chat completion, run only when a model becomes the
default: at bootstrap, on starring, on enabling into an empty table, and on
a refresh of the current default. A refused bootstrap probe has no row to
carry it, so it is kept as a runtime setting until a default exists.
"""

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import AgentModel, utcnow
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_DISCOVERY_TTL_SECONDS = 300.0
_PROBE_MESSAGE_LIMIT = 300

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
    probe_status: str | None = None
    probe_message: str | None = None
    probe_checked_at: datetime | None = None


@dataclass(frozen=True)
class BootstrapRefusal:
    message: str
    checked_at: datetime


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    message: str | None
    checked_at: datetime


@dataclass(frozen=True)
class ModelsView:
    models: list[ModelEntry]
    error: str | None
    bootstrap_refusal: BootstrapRefusal | None = None


class ModelCurationError(DomainError):
    """Raised when a curation edit would violate the one-default invariant."""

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
    model and any stored bootstrap refusal is dropped, since both only ever
    describe one provider.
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
        runtime_settings.set_value(
            db, runtime_settings.KEY_AGENT_BOOTSTRAP_REFUSAL, None, commit=False
        )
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


def probe_model(connection: Connection, model_id: str) -> ProbeResult:
    """One minimal chat completion against `model_id`, ok or refused.

    A non-2xx answer is refused with the provider's body trimmed, a network
    or other failure is refused with the exception type as its reason.
    """
    url = connection.base_url.rstrip("/") + "/chat/completions"
    headers = (
        {"Authorization": f"Bearer {connection.api_key}"} if connection.api_key else {}
    )
    body = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": 1,
    }
    ok = False
    message: str | None
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(url, headers=headers, json=body)
        ok = resp.is_success
        message = None if ok else resp.text.strip()[:_PROBE_MESSAGE_LIMIT]
        if not ok and not message:
            message = f"HTTP {resp.status_code}"
    except Exception as exc:
        logger.warning("Could not probe model %s at %s", model_id, url, exc_info=True)
        message = f"Could not reach the endpoint: {type(exc).__name__}"
    return ProbeResult(ok=ok, message=message, checked_at=utcnow())


def _apply_probe(row: AgentModel, result: ProbeResult) -> None:
    row.probe_status = "ok" if result.ok else "refused"
    row.probe_message = result.message
    row.probe_checked_at = result.checked_at


def _stored_refusal(db: Session) -> BootstrapRefusal | None:
    raw = runtime_settings.get_value(db, runtime_settings.KEY_AGENT_BOOTSTRAP_REFUSAL)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return BootstrapRefusal(
            message=data["message"],
            checked_at=datetime.fromisoformat(data["checked_at"]),
        )
    except (ValueError, KeyError, TypeError):
        logger.warning("Ignoring a malformed stored bootstrap refusal", exc_info=True)
        return None


def _store_refusal(db: Session, refusal: BootstrapRefusal | None) -> None:
    value = (
        None
        if refusal is None
        else json.dumps(
            {"message": refusal.message, "checked_at": refusal.checked_at.isoformat()}
        )
    )
    runtime_settings.set_value(
        db, runtime_settings.KEY_AGENT_BOOTSTRAP_REFUSAL, value, commit=False
    )


def _bootstrap(
    db: Session,
    connection: Connection,
    fetched: list[_FetchedModel] | None,
    *,
    refresh: bool,
) -> None:
    """Probe the first fetched id and seed it as the default when it works.

    Runs only while the table is empty. A refused probe inserts nothing and
    is stored as the bootstrap refusal, which then suppresses further probes
    until `refresh` retries. Idempotent under concurrency, a race with
    another bootstrap loses its insert to the partial unique index and is
    silently ignored.
    """
    if not fetched:
        return
    if db.query(AgentModel).first() is not None:
        return
    if not refresh and _stored_refusal(db) is not None:
        return
    candidate = fetched[0][0]
    result = probe_model(connection, candidate)
    if result.ok:
        row = AgentModel(id=candidate, is_default=True)
        _apply_probe(row, result)
        db.add(row)
        _store_refusal(db, None)
    else:
        _store_refusal(
            db,
            BootstrapRefusal(
                message=result.message or "", checked_at=result.checked_at
            ),
        )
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
    default_row = db.scalar(select(AgentModel).where(AgentModel.is_default.is_(True)))
    if refresh and default_row is not None:
        _apply_probe(default_row, probe_model(connection, default_row.id))
        db.commit()
    else:
        _bootstrap(db, connection, fetched, refresh=refresh)
    return fetched, error


def list_models(db: Session, *, refresh: bool = False) -> ModelsView:
    """Every fetched model merged with the curated rows.

    No connection resolves to an empty list with no error, since there is
    nothing to report on. Otherwise every fetched model appears in fetch
    order (enabled iff it has a row), then any enabled row the fetch did not
    return, marked unavailable: unlisted, yet still allowed (`allowed_models`).
    Each row carries its last probe, and the stored bootstrap refusal is
    reported while the table is empty. `refresh` re-probes the current
    default, or retries the bootstrap probe when there is none.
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
                    probe_status=row.probe_status if row else None,
                    probe_message=row.probe_message if row else None,
                    probe_checked_at=row.probe_checked_at if row else None,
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
                        probe_status=row.probe_status,
                        probe_message=row.probe_message,
                        probe_checked_at=row.probe_checked_at,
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
                    probe_status=row.probe_status,
                    probe_message=row.probe_message,
                    probe_checked_at=row.probe_checked_at,
                )
            )

    refusal = None if rows else _stored_refusal(db)
    return ModelsView(models=entries, error=error, bootstrap_refusal=refusal)


def update_model(
    db: Session, model_id: str, *, enabled: bool | None, default: bool | None
) -> ModelsView:
    """Apply one curation edit and return the resulting catalogue view.

    `default=True` implies enabling and probes the id, a refused probe still
    saves with its status carried. Either flag may name an id the endpoint
    does not list, which becomes an unlisted row (see `allowed_models`).
    `enabled=True` into an empty table takes the star and probes likewise.
    `enabled=False` on the default row is refused with `ModelCurationError`,
    disabling any other row (listed or not) deletes it. A no-op edit (already
    enabled, missing row, or `default=False` alone) leaves the table as-is.
    """
    still_default_msg = "Star another model before disabling the default"

    connection = resolve_connection(db)
    if connection is not None:
        _fetch_and_bootstrap(db, connection, refresh=False)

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
            # The first row is the default, so an id enabled into an empty
            # table (no connection, or a fetch that seeded nothing) takes the
            # star rather than leaving the table without one.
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
                raise ModelCurationError(still_default_msg)
            db.delete(row)
            db.commit()
    # default=False alone (or both flags absent) moves nothing, the default
    # only ever changes by starring another model.

    return list_models(db)


def allowed_models(db: Session) -> list[str]:
    """Every enabled model id, default first, rest by id.

    An enabled row is allowed whether or not the endpoint's `/models` lists
    it: a proxy's list is no authority on what it serves, so the curated
    table is the allowlist, and a model the provider refuses fails its turn
    with the provider's own reason. No connection resolves to an empty list.
    Otherwise bootstraps a fresh table before reading it (a refused
    bootstrap probe seeds nothing).
    """
    connection = resolve_connection(db)
    if connection is None:
        return []

    _fetch_and_bootstrap(db, connection, refresh=False)
    rows = db.query(AgentModel).order_by(AgentModel.id).all()
    default_id = next((row.id for row in rows if row.is_default), None)
    rest = [row.id for row in rows if row.id != default_id]
    return [default_id, *rest] if default_id is not None else rest
