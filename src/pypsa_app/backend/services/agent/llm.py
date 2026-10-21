"""The instance-wide assistant connections and the curated model catalogue.

Two connections, each a base URL and an optional key, saved value over env.
The chat connection backs every user's assistant; the decision connection is
what the decision role (Jev) sends on, and rides the chat connection until a
decision key or base URL is set (`resolve_decision_connection`). The
catalogue, discovery and probes below all describe the chat connection only.
`allowed_models` is the single source `capability`,
`/version`, session validation and the turn payload read for which model ids
a turn may use, and the settings routes are thin adapters over the functions
here.

The catalogue is the `agent_models` table, one row per *enabled* model, with
a partial unique index enforcing at most one `is_default` row. A disabled
model has no row. The live `GET {base_url}/models` fetch is cached per
(base_url, api_key) for `_DISCOVERY_TTL_SECONDS`, including failures, so
capability checks and turn starts do not hit the network per request.

The curated table is the allowlist, so an enabled id the fetch does not
return stays allowed. A probe (one minimal chat completion) runs only when a
model becomes the default or the default is refreshed. A refused bootstrap
probe has no row, so it is kept as a runtime setting until a default exists.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import AgentModel, utcnow
from pypsa_app.backend.schemas.decision import NoulQuestion
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.schemas.version import AgentState
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.jev import JevError, ask_jev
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
class ConnectionTest:
    outcome: Literal["unreachable", "key_rejected", "ok"]
    model_count: int | None
    status_code: int | None
    message: str | None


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


# Where the decision model lives unless a decision base URL says otherwise.
DECISION_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def _decision_base_url_override(db: Session) -> str | None:
    saved = runtime_settings.get_value(db, runtime_settings.KEY_DECISION_BASE_URL)
    return saved if saved is not None else settings.agent_decision_base_url


def _resolved_decision_base_url(db: Session) -> str:
    return _decision_base_url_override(db) or DECISION_DEFAULT_BASE_URL


def _resolved_decision_api_key(db: Session) -> str | None:
    saved = runtime_settings.get_value(db, runtime_settings.KEY_DECISION_API_KEY)
    return saved if saved is not None else settings.agent_decision_api_key


def _decision_standalone(db: Session) -> bool:
    """Whether the decision role has a connection of its own: a decision key
    or base URL resolves (saved or env). Unlike chat's base URL the decision
    one has no env default, so set means set and `model_fields_set` plays no
    part."""
    return (
        _resolved_decision_api_key(db) is not None
        or _decision_base_url_override(db) is not None
    )


def resolve_decision_connection(db: Session) -> Connection | None:
    """The connection the decision role (Jev) sends on.

    Its own base URL and key once either is set, chat's values never mixed
    in: a decision key alone reaches the decision base URL's default, a
    decision URL alone goes keyless. While neither is set the role rides the
    chat connection, None included.
    """
    if not _decision_standalone(db):
        return resolve_connection(db)
    return Connection(
        base_url=_resolved_decision_base_url(db),
        api_key=_resolved_decision_api_key(db),
    )


def _effective_decision_base_url(db: Session) -> str:
    """The base URL the decision role is reached beside right now; chat's
    resolved URL while it mirrors a chat connection that does not resolve.
    Only `save_connection`'s wipe rule compares it."""
    connection = resolve_decision_connection(db)
    return connection.base_url if connection is not None else _resolved_base_url(db)


def decision_connection_settings(db: Session) -> tuple[str, bool, bool]:
    """(base_url, has_api_key, mirrors_chat) for the settings GET response.

    The URL and key are the decision role's own, what a save of either would
    put in effect, never chat's; `mirrors_chat` says the role rides chat now.
    """
    return (
        _resolved_decision_base_url(db),
        _resolved_decision_api_key(db) is not None,
        not _decision_standalone(db),
    )


_CONNECTION_KEYS = (
    ("base_url", runtime_settings.KEY_BASE_URL),
    ("api_key", runtime_settings.KEY_API_KEY),
    ("decision_base_url", runtime_settings.KEY_DECISION_BASE_URL),
    ("decision_api_key", runtime_settings.KEY_DECISION_API_KEY),
)


def save_connection(db: Session, updates: dict[str, str | None]) -> bool:
    """Apply the given overrides, keys absent from `updates` stay untouched.

    Returns whether the resolved chat API key changed.

    The keys are `base_url`, `api_key`, `decision_base_url`,
    `decision_api_key` and `decision_model`.

    A None or blank value clears that override back to env (the decision
    model has no env default; clearing it unsets it). When the resolved chat
    base URL changes (ignoring a trailing slash), every curated model and any
    stored bootstrap refusal is dropped, since each only ever describes one
    provider. The decision model is dropped on the same ground when the base
    URL the decision role is in effect reached beside changes: its own URL,
    chat's while it mirrors chat, or a decision key alone moving it off a
    mirrored chat URL onto the decision default. A decision model sent in the
    same update lands after that drop.
    The setting writes and those wipes land in one commit, so a mid-way
    failure cannot save a new URL while leaving the old provider's rows
    (or vice versa).
    """
    before = _resolved_base_url(db).rstrip("/")
    key_before = _resolved_api_key(db)
    decision_before = _effective_decision_base_url(db).rstrip("/")
    for name, key in _CONNECTION_KEYS:
        if name in updates:
            runtime_settings.set_value(db, key, updates[name], commit=False)
    if _resolved_base_url(db).rstrip("/") != before:
        db.query(AgentModel).delete()
        runtime_settings.set_value(
            db, runtime_settings.KEY_AGENT_BOOTSTRAP_REFUSAL, None, commit=False
        )
    if _effective_decision_base_url(db).rstrip("/") != decision_before:
        runtime_settings.set_value(
            db, runtime_settings.KEY_DECISION_MODEL, None, commit=False
        )
    if "decision_model" in updates:
        runtime_settings.set_value(
            db,
            runtime_settings.KEY_DECISION_MODEL,
            (updates["decision_model"] or "").strip() or None,
            commit=False,
        )
    key_changed = _resolved_api_key(db) != key_before
    db.commit()
    return key_changed


def decision_model(db: Session) -> str | None:
    """The model id assigned to the `decision` role, None when unset."""
    return runtime_settings.get_value(db, runtime_settings.KEY_DECISION_MODEL)


def _list_endpoint_models(
    base_url: str, api_key: str | None
) -> tuple[list[_FetchedModel] | None, str | None, int | None]:
    """One uncached `GET {base_url}/models`.

    Returns (models, error label, HTTP status), the status None on a transport error.
    """
    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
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
    except Exception as exc:
        logger.warning("Could not list models from %s", url, exc_info=True)
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            text = _refusal_text(exc.response.text)[:_PROBE_MESSAGE_LIMIT]
            return None, text or f"HTTP {code}", code
        return None, type(exc).__name__, None
    return models, None, None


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

    models, label, status = _list_endpoint_models(base_url, api_key)
    result: _FetchResult
    if models is not None:
        result = (models, None)
    else:
        shown = str(status) if status is not None else label
        result = (None, f"Could not list models from the endpoint: {shown}")

    _discovery_cache[cache_key] = (now, result)
    return result


def _refusal_text(raw: str) -> str:
    """The provider's own sentence from a JSON body, else the trimmed text."""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.strip()
    if isinstance(data, dict):
        err = data.get("error")
        found = err.get("message") if isinstance(err, dict) else data.get("message")
        if isinstance(found, str) and found.strip():
            return found.strip()
    return raw.strip()


def probe_model(connection: Connection, model_id: str) -> ProbeResult:
    """One minimal chat completion against `model_id`, ok or refused."""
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
        message = None if ok else _refusal_text(resp.text)[:_PROBE_MESSAGE_LIMIT]
        if not ok and not message:
            message = f"HTTP {resp.status_code}"
    except Exception as exc:
        logger.warning("Could not probe model %s at %s", model_id, url, exc_info=True)
        message = f"Could not reach the endpoint: {type(exc).__name__}"
    return ProbeResult(ok=ok, message=message, checked_at=utcnow())


def _redact(message: str | None, api_key: str | None) -> str | None:
    """Hide the key a provider may echo back in its refusal body."""
    if message is None or not api_key:
        return message
    return message.replace(api_key, "***")


def test_connection(
    db: Session, base_url: str | None, api_key: str | None
) -> ConnectionTest:
    """List the endpoint's models without writing anything or touching the cache.

    Sends no completion, so `ok` means reachable, not that the key was
    accepted: some providers serve the listing without checking it.
    """
    url = base_url.strip() if base_url and base_url.strip() else None
    key = api_key.strip() if api_key and api_key.strip() else None
    connection = Connection(
        base_url=url if url is not None else _resolved_base_url(db),
        api_key=key if key is not None else _resolved_api_key(db),
    )

    fetched, label, status = _list_endpoint_models(
        connection.base_url, connection.api_key
    )
    if fetched is not None:
        return ConnectionTest("ok", len(fetched), None, None)
    outcome: Literal["key_rejected", "unreachable"] = (
        "key_rejected" if status in (401, 403) else "unreachable"
    )
    return ConnectionTest(outcome, None, status, _redact(label, connection.api_key))


# One question the endpoint answers for any model, enough to tell a working
# key from a refused one.
_DECISION_PROBE_QUESTIONS = {
    "ready": NoulQuestion(type="noul", instructions="Answer yes."),
}


def test_decision_connection(
    db: Session,
    base_url: str | None,
    api_key: str | None,
    *,
    http: httpx.AsyncClient | None = None,  # noqa: PT028 a service, not a test
) -> ConnectionTest:
    """One trivial question to the decision model, without writing anything.

    Blank fields fall back to the connection the decision role is in effect
    sending on, chat's while it mirrors chat. Needs a decision model, since
    the endpoint answers for one. `ok` means the model answered; a 401 or 403
    from the endpoint is `key_rejected`, any other failure `unreachable`.
    `http` is the client to send with, for tests.
    """
    model = decision_model(db)
    if model is None:
        msg = "Set a decision model before testing it"
        raise DomainError(msg, status_code=422)
    effective = resolve_decision_connection(db)
    url = base_url.strip() if base_url and base_url.strip() else None
    key = api_key.strip() if api_key and api_key.strip() else None
    if url is None:
        url = effective.base_url if effective else _resolved_decision_base_url(db)
    if key is None and effective is not None:
        key = effective.api_key
    config = ModelConfig(model=model, api_key=key, base_url=url, kind="decision")
    try:
        asyncio.run(
            ask_jev(config, "A connection test.", _DECISION_PROBE_QUESTIONS, http=http)
        )
    except JevError as exc:
        outcome: Literal["key_rejected", "unreachable"] = (
            "key_rejected" if exc.upstream_status in (401, 403) else "unreachable"
        )
        return ConnectionTest(
            outcome, None, exc.upstream_status, _redact(exc.detail, key)
        )
    return ConnectionTest("ok", None, None, None)


def save_and_test(db: Session, updates: dict[str, str | None]) -> ConnectionTest | None:
    """Save the overrides, then test the resolved connection, if there is one.

    A new key re-probes the starred default, so its badge describes the key
    chat will use. A refused probe is stored on the row and never fails the save.
    """
    key_changed = save_connection(db, updates)
    connection = resolve_connection(db)
    if connection is None:
        return None
    if key_changed:
        _reprobe_default(db, connection)
    return test_connection(db, None, None)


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


def _stored_refusal(db: Session) -> BootstrapRefusal | None:
    raw = runtime_settings.get_value(db, runtime_settings.KEY_AGENT_BOOTSTRAP_REFUSAL)
    if raw is None:
        return None
    data = json.loads(raw)
    return BootstrapRefusal(
        message=data["message"],
        checked_at=datetime.fromisoformat(data["checked_at"]),
    )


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

    Runs only while the table is empty. A refused probe is stored as the
    bootstrap refusal, which suppresses further probes until `refresh`.
    Idempotent under concurrency, a racing insert loses to the partial
    unique index and is ignored.
    """
    if not fetched:
        return
    if db.query(AgentModel).first() is not None:
        return
    if not refresh and _stored_refusal(db) is not None:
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
                BootstrapRefusal(message=result.message, checked_at=result.checked_at),
            )
        db.commit()
    except IntegrityError:
        db.rollback()


def _fetch_and_bootstrap(
    db: Session, connection: Connection, *, refresh: bool
) -> _FetchResult:
    fetched, error = _fetch_models(
        connection.base_url, connection.api_key, refresh=refresh
    )
    if refresh:
        _reprobe_default(db, connection)
    _bootstrap(db, connection, fetched, refresh=refresh)
    return fetched, error


def list_models(db: Session, *, refresh: bool = False) -> ModelsView:
    """Every fetched model merged with the curated rows.

    No connection resolves to an empty list with no error, since there is
    nothing to report on. Otherwise every fetched model appears in fetch
    order (enabled iff it has a row), then any enabled row the fetch did not
    return, marked unavailable: unlisted, yet still allowed (`allowed_models`).
    The stored bootstrap refusal is reported while the table is empty.
    `refresh` re-probes the current default, or retries the bootstrap probe.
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
    saves. Either flag may name an id the endpoint does not list.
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
                raise ModelCurationError(still_default_msg)
            db.delete(row)
            db.commit()
    # default=False alone (or both flags absent) moves nothing, the default
    # only ever changes by starring another model.

    return list_models(db)


def allowed_models(db: Session) -> list[str]:
    """Every enabled model id, default first, rest by id.

    An enabled row is allowed whether or not the endpoint's `/models` lists
    it: a proxy's list is no authority on what it serves (the codex proxy
    leaves out models its upstream accepts and lists ones it refuses), so the
    curated table is the allowlist, and a model the provider refuses fails
    its turn with the provider's own reason. No connection resolves to an
    empty list, otherwise a fresh table is bootstrapped first.
    """
    connection = resolve_connection(db)
    if connection is None:
        return []

    _fetch_and_bootstrap(db, connection, refresh=False)
    rows = db.query(AgentModel).order_by(AgentModel.id).all()
    default_id = next((row.id for row in rows if row.is_default), None)
    rest = [row.id for row in rows if row.id != default_id]
    return [default_id, *rest] if default_id is not None else rest


@dataclass
class AgentCapability:
    state: AgentState
    models: list[str]


def agent_capability(db: Session) -> AgentCapability:
    """The assistant's state and allowed models for this instance.

    `unconfigured` means no usable model exists, `ready` means a turn can start.
    """
    models = allowed_models(db)
    state: AgentState = "ready" if models else "unconfigured"
    return AgentCapability(state=state, models=models)
