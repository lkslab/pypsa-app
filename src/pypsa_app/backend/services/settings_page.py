"""The generic settings page: every in-scope field with its resolved state."""

from pydantic_core import to_jsonable_python
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.settings import InstanceSettingsResponse, SettingField
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.runtime_settings import FieldView
from pypsa_app.backend.settings import FIELD_CATEGORIES


def _to_field(view: FieldView) -> SettingField:
    value = None if view.secret else to_jsonable_python(view.value)
    return SettingField(
        name=view.name,
        label=view.label,
        env_var=view.env_var,
        category=view.category,
        description=view.description,
        control=view.control,
        options=list(view.options) if view.options is not None else None,
        nullable=view.nullable,
        editable=view.editable,
        scope=view.scope,
        source=view.source,
        value=value,
        default=None if view.secret else to_jsonable_python(view.default),
        is_set=view.value is not None,
        locked=view.pinned or view.editable == "boot",
        pending_restart=view.pending_restart,
    )


def instance_settings() -> InstanceSettingsResponse:
    """Every field in scope for the running mode, with the categories in order."""
    fields = [_to_field(v) for v in runtime_settings.describe()]
    present = {f.category for f in fields}
    return InstanceSettingsResponse(
        categories=[c for c in FIELD_CATEGORIES if c in present], fields=fields
    )


def field_state(name: str) -> SettingField:
    """The state of one in-scope field, else the write service's refusal."""
    for view in runtime_settings.describe():
        if view.name == name:
            return _to_field(view)
    msg = f"{name}: unknown setting"
    raise UnprocessableError(msg)


def write_field(
    db: Session, name: str, value: object | None, *, actor: str
) -> SettingField:
    """Store one override, or clear it with `None`, and return the field's new state."""
    field_state(name)  # refuses unknown, out-of-scope and retired names first
    runtime_settings.write(db, {name: value}, actor=actor)
    return field_state(name)
