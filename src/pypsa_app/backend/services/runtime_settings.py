"""The settings write service and the per-field view.

Every write builds the full settings model with the edit merged in, so every
validator runs before anything is stored.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError
from pydantic_core import to_jsonable_python
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.jobs_nudge import JobNudge
from pypsa_app.backend.models import RuntimeSetting
from pypsa_app.backend.services.access import audit
from pypsa_app.backend.services.llm import catalogue
from pypsa_app.backend.settings import (
    FIELD_EDITABLE,
    FIELD_SCOPES,
    Editable,
    Settings,
    settings,
)

logger = logging.getLogger(__name__)

SETTINGS_RELOAD_SECONDS = 60

# Field listeners run inside the write transaction with the old and new values.
_LISTENERS: Mapping[str, Callable[[Session, Any, Any], None]] = {
    "agent_llm_base_url": catalogue.reset_for_base_url,
}


def _refusal(field: str, reason: str) -> UnprocessableError:
    """A refused settings write, worded `<field>: <reason>`."""
    return UnprocessableError(f"{field}: {reason}")


@dataclass(frozen=True)
class WriteReport:
    """The class of each written field."""

    changed: dict[str, Editable]


@dataclass(frozen=True)
class FieldView:
    name: str
    value: Any
    source: Literal["default", "env", "override"]
    default: Any
    editable: Editable
    scope: str
    pinned: bool
    pending_restart: bool
    label: str
    env_var: str
    category: str
    description: str
    control: settings_module.Control
    options: tuple[str, ...] | None
    nullable: bool
    secret: bool


def load_overrides(db: Session) -> dict[str, Any]:
    """The stored overrides by field name, leniently.

    A missing table gives `{}`, since `create_app` reads before migrating. Unknown
    keys, `boot` keys and values that are not JSON are skipped with a warning.
    """
    if not inspect(db.get_bind()).has_table(RuntimeSetting.__tablename__):
        return {}
    overrides: dict[str, Any] = {}
    for row in db.query(RuntimeSetting).all():
        if row.key not in FIELD_EDITABLE:
            logger.warning("Skipping stored setting %s: unknown setting", row.key)
        elif FIELD_EDITABLE[row.key] == "boot":
            logger.warning("Skipping stored setting %s: a boot setting", row.key)
        else:
            try:
                overrides[row.key] = json.loads(row.value)
            except ValueError:
                logger.warning("Skipping stored setting %s: not JSON", row.key)
    return overrides


def reload(db: Session, *, at_boot: bool = False) -> Settings:
    """Rebuild the layered settings from the stored overrides and install them."""
    return settings_module.install_layered(load_overrides(db), at_boot=at_boot)


def _refuse_edits(edits: Mapping[str, Any]) -> None:
    pinned = settings_module.pinned_fields()
    out_of_scope = settings_module.out_of_scope_fields(settings.mode)
    for name in edits:
        if name not in FIELD_EDITABLE or name in out_of_scope:
            raise _refusal(name, "unknown setting")
        if settings_module.is_retired(name):
            # A stale row of a retired field can still be dropped, never set.
            if edits[name] is None:
                continue
            raise _refusal(name, "unknown setting")
        if FIELD_EDITABLE[name] == "boot":
            raise _refusal(name, "set only by the environment at startup")
        if name in pinned:
            raise _refusal(name, f"pinned by the environment ({name.upper()})")


def _validation_refusal(exc: ValidationError, edits: Mapping[str, Any]) -> Exception:
    """Name the edited field the first error points at, else the first edited one."""
    first = exc.errors()[0]
    loc = first["loc"]
    field = loc[0] if loc and loc[0] in edits else next(iter(edits))
    return _refusal(str(field), first["msg"])


def write(db: Session, edits: Mapping[str, Any], *, actor: str) -> WriteReport:
    """Validate and store the edits, then install them in this process.

    `None` in `edits` unsets the field. A refused write stores nothing and raises
    `UnprocessableError`.
    """
    _refuse_edits(edits)
    merged = load_overrides(db)
    for name, value in edits.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = value
    try:
        candidate = settings_module.build_candidate(merged)
    except ValidationError as exc:
        raise _validation_refusal(exc, edits) from exc

    dumped = candidate.model_dump(mode="json")
    old = {name: settings_module.configured_value(name) for name in edits}
    set_names = []
    for name, value in edits.items():
        default = to_jsonable_python(settings_module.field_default(name, settings.mode))
        row = db.get(RuntimeSetting, name)
        if value is None or dumped[name] == default:
            if row is not None:
                db.delete(row)
            continue
        set_names.append(name)
        if row is None:
            db.add(
                RuntimeSetting(
                    key=name, value=json.dumps(dumped[name]), updated_by=actor
                )
            )
        else:
            row.value = json.dumps(dumped[name])
            row.updated_by = actor
    db.flush()
    for name, listener in _LISTENERS.items():
        if name in edits:
            listener(db, old[name], getattr(candidate, name))
    db.commit()
    for name in edits:
        audit.audit_settings_event(
            "settings.set" if name in set_names else "settings.unset",
            actor=actor,
            field=name,
            editable=FIELD_EDITABLE[name],
        )
    reload(db)
    _publish_change()
    return WriteReport({name: FIELD_EDITABLE[name] for name in edits})


def unset(db: Session, name: str, *, actor: str) -> WriteReport:
    """Remove the stored override of one field."""
    return write(db, {name: None}, actor=actor)


def _publish_change() -> None:
    """Nudge the other processes to reload, over the jobs nudge transport."""
    jobs_nudge.current().publish_settings()


def _reload_fresh() -> None:
    with new_session() as db:
        reload(db)


async def watch(nudge: JobNudge, interval: float = SETTINGS_RELOAD_SECONDS) -> None:
    """Rebuild the settings on every nudge and at every interval, forever.

    A lost nudge or a missing Redis costs at most one interval. A failing reload
    logs and keeps the old model.
    """
    while True:
        await nudge.wait_settings(interval)
        try:
            await asyncio.to_thread(_reload_fresh)
        except Exception:
            logger.exception("Settings reload failed, keeping the current settings")


def _pending_restart(name: str, running: Any, pinned: frozenset[str]) -> bool:
    """Whether a fresh boot would use a value other than the running one."""
    if name in pinned:
        return False
    return bool(settings_module.next_boot_value(name, settings.mode) != running)


def describe() -> list[FieldView]:
    """Every field in scope for the running mode, in schema order."""
    pinned = settings_module.pinned_fields()
    out_of_scope = settings_module.out_of_scope_fields(settings.mode)
    views = []
    for name, editable in FIELD_EDITABLE.items():
        if name in out_of_scope or settings_module.is_retired(name):
            continue
        field = Settings.model_fields[name]
        control, options = settings_module.field_control(name)
        default = settings_module.field_default(name, settings.mode)
        views.append(
            FieldView(
                name=name,
                value=settings_module.configured_value(name),
                source=settings_module.field_source(name),
                default=default,
                editable=editable,
                scope=FIELD_SCOPES[name],
                pinned=name in pinned,
                pending_restart=editable == "restart"
                and _pending_restart(name, getattr(settings, name), pinned),
                label=settings_module.field_label(name),
                env_var=settings_module.env_var(name),
                category=settings_module.field_category(name),
                description=field.description or "",
                control=control,
                options=options,
                nullable=settings_module.field_nullable(name),
                secret=name in settings_module.FIELD_SECRETS,
            )
        )
    return views
