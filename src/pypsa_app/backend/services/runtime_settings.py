"""Generic global key-value settings store.

A small table a local user (or, for the password-login override, an admin)
edits from the UI. Server mode keeps most of these env-only, aside from the
password login override. `services/agent/llm.py` is the only other reader,
for the agent connection keys and the bootstrap refusal.
"""

from sqlalchemy.orm import Session

from pypsa_app.backend.models import RuntimeSetting
from pypsa_app.backend.settings import settings

KEY_API_KEY = "agent_llm_api_key"
KEY_BASE_URL = "agent_llm_base_url"
# The model id serving the `decision` role, on the same connection as chat.
KEY_DECISION_MODEL = "agent_decision_model"
# JSON {"message", "checked_at"}: the bootstrap probe's refusal while no default exists.
KEY_AGENT_BOOTSTRAP_REFUSAL = "agent_bootstrap_refusal"
KEY_PASSWORD_LOGIN_OVERRIDE = "password_login_override"  # noqa: S105 a key name, not a credential


def get_value(db: Session, key: str) -> str | None:
    """The stored override for key, or None when nothing is stored."""
    row = db.get(RuntimeSetting, key)
    return row.value if row is not None else None


def set_value(db: Session, key: str, value: str | None, *, commit: bool = True) -> None:
    """Set the override for key. A None or blank value deletes the row.

    `commit=False` flushes the write instead, so a later read on `db` in the
    same transaction sees it, without ending the transaction the caller may
    still need to extend (`services/agent/llm.py`'s `save_connection` folds a
    base URL change and the curated-model wipe it can trigger into one
    commit).
    """
    row = db.get(RuntimeSetting, key)
    if value is None or not value.strip():
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(RuntimeSetting(key=key, value=value))
    else:
        row.value = value
    if commit:
        db.commit()
    else:
        db.flush()


def password_login_enabled(db: Session) -> bool:
    """Whether password login is offered, on unless oidc_only, unless overridden.

    The override is a used escape hatch, an admin flips password login back
    on for an OIDC-only instance from the runtime store when the IdP is down.
    """
    if not settings.oidc_only:
        return True
    return get_value(db, KEY_PASSWORD_LOGIN_OVERRIDE) == "true"
