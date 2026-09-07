"""Generic runtime settings store and agent LLM config resolution.

The store is a small key-value table a local user edits from the UI. Values
resolve DB override first, then the matching env field on settings (which
already folds env over its own default). Server mode keeps these env-only.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from pypsa_app.backend.models import RuntimeSetting, UserSetting
from pypsa_app.backend.settings import settings

KEY_MODELS = "agent_llm_models"
KEY_API_KEY = "agent_llm_api_key"
KEY_BASE_URL = "agent_llm_base_url"
KEY_PASSWORD_LOGIN_OVERRIDE = "password_login_override"  # noqa: S105 -- a key name, not a credential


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
    """Whether password login is offered: on unless oidc_only, unless overridden.

    The override is a used escape hatch: an admin flips password login back on
    for an OIDC-only instance from the runtime store when the IdP is down.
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


def resolve_agent_llm(db: Session, user_id: UUID | None = None) -> AgentLLMConfig:
    """The resolved fields for display, always populated with override-or-default."""
    models_raw = get_value(db, KEY_MODELS, user_id)
    models = (
        _parse_models(models_raw)
        if models_raw is not None
        else settings.resolved_agent_models
    )

    api_key = get_value(db, KEY_API_KEY, user_id)
    if api_key is None:
        api_key = settings.agent_llm_api_key

    base_url = get_value(db, KEY_BASE_URL, user_id)
    if base_url is None:
        base_url = settings.agent_llm_base_url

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
