"""Generate .env.example and markdown docs from Pydantic settings.

Renders three settings classes: the app's own `Settings`, then the exec host's
`VmSettings` (`VM_<FIELD>` names) and `ExecHostSettings` (`EXEC_HOST_<FIELD>`
names, `EXEC_RUNTIME` for `runtime`), both from `runner.exechost.settings`.
Rows group under each field's `category`. The exec host's sections render
commented, since compose's `environment:` blocks set them, not the app's dotenv
file. Variables the app section already renders (`EXEC_RUNTIME`,
`EXEC_HOST_SECRET`) are not repeated.
"""

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from pypsa_app.backend.settings import DERIVED_DATABASE_URL, Settings
from runner.exechost.settings import ExecHostSettings, VmSettings

ROOT = Path(__file__).parent.parent
logger = logging.getLogger(__name__)

# Fields rendered uncommented with this fixed value instead of the code
# default, so the generated env example actually boots server mode.
SERVER_TEMPLATE: dict[str, str] = {
    "mode": "server",
    "data_dir": "/var/lib/pypsa-app",
    "database_url": "postgresql://pypsa_app:changeme@localhost:5432/pypsa_app",
    "redis_url": "redis://localhost:6379/0",
    "store_bucket_endpoint": "http://localhost:3900",
    "store_bucket_name": "pypsa-app",
    "store_bucket_access_key_id": "changeme",
    "store_bucket_secret_access_key": "changeme",
}

DOCKER_VARS = """
# Docker Compose
# --------------
# These variables are only used by Docker Compose, not by the Python application.

# Application port
APP_PORT=8000

# PostgreSQL settings (used by postgres container and to build DATABASE_URL)
POSTGRES_DB=pypsa_app
POSTGRES_USER=pypsa_app
POSTGRES_PASSWORD=changeme
"""


def get_extra(field: FieldInfo, key: str, default: Any = None) -> Any:
    return (field.json_schema_extra or {}).get(key, default)


def format_val(v: Any) -> str | None:
    # Required fields carry PydanticUndefined, not a real default; render blank.
    # DERIVED_DATABASE_URL is an internal sentinel, not a value to set,
    # render it blank too.
    if v is None or v is PydanticUndefined or v == DERIVED_DATABASE_URL:
        return None
    return str(v).lower() if isinstance(v, bool) else str(v)


def mode_defaults(field: FieldInfo) -> dict[str, Any] | None:
    """Per-mode values of a mode-aware default factory, else None."""
    factory = field.default_factory
    if factory is None or not field.default_factory_takes_validated_data:
        return None
    return {mode: factory({"mode": mode}) for mode in ("local", "server")}


def default_for_env(field: FieldInfo) -> Any:
    """The default the env template shows, the server one."""
    per_mode = mode_defaults(field)
    return field.default if per_mode is None else per_mode["server"]


def default_for_docs(field: FieldInfo) -> str | None:
    per_mode = mode_defaults(field)
    if per_mode is None:
        val = format_val(field.default)
        return None if val is None else f"`{val}`"
    return ", ".join(f"`{v}` ({mode})" for mode, v in per_mode.items())


def is_commented(field: FieldInfo) -> bool:
    dep = get_extra(field, "depends_on")
    if not dep:
        return field.default is None
    dep_field = Settings.model_fields.get(dep)
    return dep_field and dep_field.default in (None, False)


def grouped_fields() -> dict[str, list[tuple[str, FieldInfo]]]:
    groups: dict[str, list[tuple[str, FieldInfo]]] = defaultdict(list)
    for name, field in Settings.model_fields.items():
        if get_extra(field, "renamed_to"):
            continue
        groups[get_extra(field, "category", "Other")].append((name, field))
    return groups


def exec_host_process_fields() -> dict[str, list[tuple[str, FieldInfo]]]:
    """The exec host's fields as (env name, field), grouped by `category`.

    `VmSettings` first, then `ExecHostSettings` minus the fields `Settings`
    already renders.
    """
    groups: dict[str, list[tuple[str, FieldInfo]]] = defaultdict(list)
    for name, field in VmSettings.model_fields.items():
        groups[get_extra(field, "category")].append((f"VM_{name.upper()}", field))
    for name, field in ExecHostSettings.model_fields.items():
        env_name = "EXEC_RUNTIME" if name == "runtime" else f"EXEC_HOST_{name.upper()}"
        if env_name.lower() not in Settings.model_fields:
            groups[get_extra(field, "category")].append((env_name, field))
    return groups


def render_env_field(
    lines: list[str], env_name: str, field: FieldInfo, *, force_commented: bool
) -> None:
    """Append one field's `.env.example` lines (comment + KEY=value)."""
    if field.description:
        lines.append(f"# {field.description}")
    field_name = env_name.lower()
    if field_name in SERVER_TEMPLATE:
        val: str | None = SERVER_TEMPLATE[field_name]
        prefix = ""
    else:
        val = format_val(default_for_env(field))
        if val is None:
            val = get_extra(field, "example")
        prefix = "# " if (force_commented or is_commented(field)) else ""
    lines += [f"{prefix}{env_name}={val or ''}", ""]


def render_doc_section(
    heading: str, rows: list[tuple[str, FieldInfo, str, str]]
) -> list[str]:
    """One `## heading` table: rows of (env name, field, mode, editable)."""
    lines = [
        f"## {heading}",
        "",
        "| Variable | Description | Default | Mode | Editable |",
        "|----------|-------------|---------|------|----------|",
    ]
    for env_name, field, mode, editable in rows:
        default_str = default_for_docs(field) or "-"
        description = field.description or ""
        lines.append(
            f"| `{env_name}` | {description} | {default_str} | {mode} | {editable} |"
        )
    lines.append("")
    return lines


def generate_env() -> str:
    lines = [
        "# Copy this file to .env and adjust values as needed.",
        "# This template configures a server-mode deployment (the compose stack).",
        "# Local mode reads the same names from .env or the environment, and",
        "# docs/configuration.md gives each name's scope.",
        "",
    ]
    for cat, fields in grouped_fields().items():
        lines += [f"# {cat}", "# " + "-" * len(cat), ""]
        for name, field in fields:
            render_env_field(lines, name.upper(), field, force_commented=False)

    for heading, fields in exec_host_process_fields().items():
        lines += [f"# {heading}", "# " + "-" * len(heading), ""]
        for env_name, field in fields:
            render_env_field(lines, env_name, field, force_commented=True)

    return "\n".join(lines) + DOCKER_VARS


def generate_docs() -> str:
    lines = [
        "# Configuration Reference",
        "",
        "Environment variables for PyPSA App.",
        "",
        (
            "The Mode column reads `both`, `server` or `local` for the app's own "
            "settings, the modes that may set the variable (read from the app's "
            "own env file); `vm` marks a variable that "
            "only the exec host reads (`VM_` prefix); `exec-host` "
            "marks a variable read by the separate exec host process "
            "(`EXEC_HOST_` prefix), which alone runs jobs and tool calls. "
            "Neither is set through the app's own env file. "
            "The Editable column reads `boot` (env or default only), `restart` "
            "(editable and stored, applied at startup) or `live` (applied at the "
            "next read) for the app's own settings, `-` for the exec host's."
        ),
        "",
    ]
    for cat, fields in grouped_fields().items():
        rows = [
            (
                name.upper(),
                field,
                get_extra(field, "scope"),
                get_extra(field, "editable"),
            )
            for name, field in fields
        ]
        lines += render_doc_section(cat, rows)

    for heading, fields in exec_host_process_fields().items():
        lines += render_doc_section(
            heading,
            [
                (
                    env_name,
                    field,
                    "vm" if env_name.startswith("VM_") else "exec-host",
                    "-",
                )
                for env_name, field in fields
            ],
        )
    return "\n".join(lines)


if __name__ == "__main__":
    (ROOT / "compose/.env.example").write_text(generate_env())
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/configuration.md").write_text(generate_docs())
    logger.info("Generated compose/.env.example and docs/configuration.md")
