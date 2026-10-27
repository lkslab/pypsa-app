"""Generic global key-value settings store.

A small table a local user (or, for the password-login override, an admin)
edits from the UI. Server mode keeps most of these env-only, aside from the
password login override. `services/accounts/password_login.py` reads and sets that
override on behalf of the auth route, the version service and the CLI;
`services/agent/llm.py` reads the keys of the two agent connections (chat,
and the decision role's own URL and key), the decision model and the
bootstrap refusal.
"""

from sqlalchemy.orm import Session

from pypsa_app.backend.models import RuntimeSetting

KEY_API_KEY = "agent_llm_api_key"
KEY_BASE_URL = "agent_llm_base_url"
# The decision role's own connection: endpoint and key, saved over env.
KEY_DECISION_URL = "agent_decision_url"
KEY_DECISION_API_KEY = "agent_decision_api_key"
# The model id serving the `decision` role, on the decision connection.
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
