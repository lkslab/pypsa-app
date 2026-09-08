"""Generic runtime settings store and agent LLM config resolution.

The store is a small key-value table a local user edits from the UI. Values
resolve DB override first, then the matching env field on settings (which
already folds env over its own default). Server mode keeps these env-only.
"""

import logging
import time
from dataclasses import dataclass
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from pypsa_app.backend.models import RuntimeSetting, UserSetting
from pypsa_app.backend.settings import Settings, settings

logger = logging.getLogger(__name__)

KEY_MODELS = "agent_llm_models"
KEY_API_KEY = "agent_llm_api_key"
KEY_BASE_URL = "agent_llm_base_url"
KEY_PASSWORD_LOGIN_OVERRIDE = "password_login_override"  # noqa: S105 a key name, not a credential

# The base URL the built-in claude-sonnet-4-5 default belongs to, so a resolved
# URL that differs is treated as another provider whose models are discovered.
# Stored without a trailing slash so the comparison ignores that difference.
_ANTHROPIC_DEFAULT_BASE_URL: str = Settings.model_fields[
    "agent_llm_base_url"
].default.rstrip("/")

_DISCOVERY_TTL_SECONDS = 300.0
# Per (base_url, api_key), the monotonic fetch time and the discovered ids.
_discovery_cache: dict[tuple[str, str | None], tuple[float, list[str]]] = {}


def get_value(db: Session, key: str, user_id: UUID | None = None) -> str | None:
    """The effective override for key: per-user first, then global, else None."""
    if user_id is not None:
        user_row = db.get(UserSetting, (user_id, key))
        if user_row is not None:
            return user_row.value
    row = db.get(RuntimeSetting, key)
    return row.value if row is not None else None


def set_value(
    db: Session, key: str, value: str | None, user_id: UUID | None = None
) -> None:
    """Set the override for key. A None or blank value deletes the row.

    Writes the per-user row when user_id is given, otherwise the global row.
    """
    if user_id is not None:
        user_row = db.get(UserSetting, (user_id, key))
        if value is None or not value.strip():
            if user_row is not None:
                db.delete(user_row)
                db.commit()
            return
        if user_row is None:
            db.add(UserSetting(user_id=user_id, key=key, value=value))
        else:
            user_row.value = value
        db.commit()
        return

    row = db.get(RuntimeSetting, key)
    if value is None or not value.strip():
        if row is not None:
            db.delete(row)
            db.commit()
        return
    if row is None:
        db.add(RuntimeSetting(key=key, value=value))
    else:
        row.value = value
    db.commit()


def password_login_enabled(db: Session) -> bool:
    """Whether password login is offered, on unless oidc_only, unless overridden.

    The override is a used escape hatch, an admin flips password login back
    on for an OIDC-only instance from the runtime store when the IdP is down.
    """
    if not settings.oidc_only:
        return True
    return get_value(db, KEY_PASSWORD_LOGIN_OVERRIDE) == "true"


@dataclass
class AgentLLMConfig:
    models: list[str]
    api_key: str | None
    base_url: str


def _parse_models(raw: str) -> list[str]:
    return [m.strip() for m in raw.split(",") if m.strip()]


def _env_models_configured() -> bool:
    """True when AGENT_LLM_MODELS was set to a non-blank value in the environment.

    An unset or blank env value leaves the built-in default in place, which is
    not an operator-chosen allowlist, so it does not count as configured.
    """
    return "agent_llm_models" in settings.model_fields_set and bool(
        settings.resolved_agent_models
    )


def _discover_models(base_url: str, api_key: str | None) -> list[str]:
    """The provider's model ids from its OpenAI-compatible ``/models`` endpoint.

    Cached per (base_url, api_key) for _DISCOVERY_TTL_SECONDS so capability
    checks and turn starts do not fetch per request. A fetch failure or empty
    response resolves to an empty list, which the downstream bool(models) gate
    reads as the assistant being unavailable, and is logged once per cache
    window.
    """
    key = (base_url, api_key)
    now = time.monotonic()
    cached = _discovery_cache.get(key)
    if cached is not None and now - cached[0] < _DISCOVERY_TTL_SECONDS:
        return cached[1]

    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    models: list[str] = []
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json().get("data", [])
        models = [m["id"] for m in data if isinstance(m, dict) and m.get("id")]
    except Exception:
        logger.warning("Agent model discovery failed for %s", url, exc_info=True)

    _discovery_cache[key] = (now, models)
    return models


def resolve_agent_llm(db: Session, user_id: UUID | None = None) -> AgentLLMConfig:
    """The resolved fields for display, always populated with override-or-default.

    Models resolve as a stored override first, then an explicit AGENT_LLM_MODELS
    env list, then the provider's own ``/models`` listing when the base URL
    points away from the Anthropic default and no list is configured. With the
    Anthropic base URL and no configured list, the built-in default stands.
    """
    api_key = get_value(db, KEY_API_KEY, user_id)
    if api_key is None:
        api_key = settings.agent_llm_api_key

    base_url = get_value(db, KEY_BASE_URL, user_id)
    if base_url is None:
        base_url = settings.agent_llm_base_url

    is_anthropic_default = base_url.rstrip("/") == _ANTHROPIC_DEFAULT_BASE_URL
    models_raw = get_value(db, KEY_MODELS, user_id)
    if models_raw is not None:
        models = _parse_models(models_raw)
    elif _env_models_configured() or is_anthropic_default:
        models = settings.resolved_agent_models
    else:
        models = _discover_models(base_url, api_key)

    return AgentLLMConfig(models=models, api_key=api_key, base_url=base_url)


def agent_llm_config(db: Session, user_id: UUID | None = None) -> AgentLLMConfig | None:
    """The resolved agent LLM config, or None when unconfigured.

    Unconfigured means no usable provider. The shipped Anthropic default
    without a key is not usable, so a config is returned only when an api_key
    resolves or a base_url override is stored (a local endpoint needs no key).
    """
    config = resolve_agent_llm(db, user_id)
    has_base_url_override = get_value(db, KEY_BASE_URL, user_id) is not None
    if config.api_key is None and not has_base_url_override:
        return None
    return config
