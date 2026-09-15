"""Generate .env.example and markdown docs from Pydantic settings.

Renders three settings classes: the app's own `Settings` (grouped by its
per-field `category`), then `agent.settings.AgentSettings` under
one `Agent service` heading with `AGENT_<FIELD>` names, then
`snakedispatch.config.LauncherConfig` under one `Snakedispatch launcher`
heading with `SNAKEDISPATCH_<FIELD>` names and nested
`SNAKEDISPATCH_SSH__<FIELD>` names for `SSHSettings`. Those two sections
render every line commented, since they configure separate processes, not
the app's own env file — except `AGENT_EXEC_RUNTIME`, which the app section
already renders once (it must equal the agent service's own setting).
"""

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from agent.settings import AgentSettings
from pypsa_app.backend.settings import DERIVED_DATABASE_URL, Settings
from snakedispatch.config import LauncherConfig, SSHSettings

ROOT = Path(__file__).parent.parent
logger = logging.getLogger(__name__)

AGENT_SERVICE_HEADING = "Agent service"
SNAKEDISPATCH_HEADING = "Snakedispatch launcher"

# exec_runtime is rendered once already, as the app's own AGENT_EXEC_RUNTIME
# (Settings.agent_exec_runtime), which must equal this value.
_AGENT_FIELDS_SHARED_WITH_APP = frozenset({"exec_runtime"})

# Fields rendered uncommented with this fixed value instead of the code
# default, so the generated env example actually boots server mode.
SERVER_TEMPLATE: dict[str, str] = {
    "mode": "server",
    "data_dir": "/var/lib/pypsa-app",
    "database_url": "postgresql://pypsa_app:changeme@localhost:5432/pypsa_app",
    "redis_url": "redis://localhost:6379/0",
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
POSTGRES_PORT=5432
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


def is_commented(field: FieldInfo) -> bool:
    dep = get_extra(field, "depends_on")
    if not dep:
        return field.default is None
    dep_field = Settings.model_fields.get(dep)
    return dep_field and dep_field.default in (None, False)


def grouped_fields() -> dict[str, list[tuple[str, FieldInfo]]]:
    groups: dict[str, list[tuple[str, FieldInfo]]] = defaultdict(list)
    for name, field in Settings.model_fields.items():
        groups[get_extra(field, "category", "Other")].append((name, field))
    return groups


def agent_service_fields() -> list[tuple[str, FieldInfo]]:
    """AgentSettings fields as (env name, field), AGENT_-prefixed.

    Excludes exec_runtime, rendered once already as the app's own
    AGENT_EXEC_RUNTIME.
    """
    return [
        (f"AGENT_{name.upper()}", field)
        for name, field in AgentSettings.model_fields.items()
        if name not in _AGENT_FIELDS_SHARED_WITH_APP
    ]


def snakedispatch_fields() -> list[tuple[str, FieldInfo]]:
    """LauncherConfig fields as (env name, field), SNAKEDISPATCH_-prefixed.

    ssh itself is a nested settings object with no scalar env var; its
    fields render as SNAKEDISPATCH_SSH__<FIELD> instead.
    """
    fields = [
        (f"SNAKEDISPATCH_{name.upper()}", field)
        for name, field in LauncherConfig.model_fields.items()
        if name != "ssh"
    ]
    fields += [
        (f"SNAKEDISPATCH_SSH__{name.upper()}", field)
        for name, field in SSHSettings.model_fields.items()
    ]
    return fields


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
        val = format_val(field.default)
        prefix = "# " if (force_commented or is_commented(field)) else ""
    lines += [f"{prefix}{env_name}={val or ''}", ""]


def render_doc_section(
    heading: str, rows: list[tuple[str, FieldInfo, str]]
) -> list[str]:
    """One `## heading` table: rows of (env name, field, mode column value)."""
    lines = [
        f"## {heading}",
        "",
        "| Variable | Description | Default | Mode |",
        "|----------|-------------|---------|------|",
    ]
    for env_name, field, mode in rows:
        val = format_val(field.default)
        default_str = "-" if val is None else f"`{val}`"
        lines.append(
            f"| `{env_name}` | {field.description or ''} | {default_str} | {mode} |"
        )
    lines.append("")
    return lines


def generate_env() -> str:
    lines = [
        "# Copy this file to .env and adjust values as needed.",
        "# This template configures a server-mode deployment (the compose stack);",
        "# local mode reads no env file.",
        "",
    ]
    for cat, fields in grouped_fields().items():
        lines += [f"# {cat}", "# " + "-" * len(cat), ""]
        for name, field in fields:
            render_env_field(lines, name.upper(), field, force_commented=False)

    for heading, fields in (
        (AGENT_SERVICE_HEADING, agent_service_fields()),
        (SNAKEDISPATCH_HEADING, snakedispatch_fields()),
    ):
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
            "The Mode column reads `both` or `server` for the app's own settings "
            "(read from the app's own env file); `agent` marks a variable read by "
            "the separate agent service (`AGENT_` prefix) and `snakedispatch` one "
            "read by the separate launcher process (`SNAKEDISPATCH_` prefix) — "
            "neither is set through the app's env file."
        ),
        "",
    ]
    for cat, fields in grouped_fields().items():
        rows = [
            (
                name.upper(),
                field,
                "server" if get_extra(field, "server_only") else "both",
            )
            for name, field in fields
        ]
        lines += render_doc_section(cat, rows)

    lines += render_doc_section(
        AGENT_SERVICE_HEADING,
        [(env_name, field, "agent") for env_name, field in agent_service_fields()],
    )
    lines += render_doc_section(
        SNAKEDISPATCH_HEADING,
        [
            (env_name, field, "snakedispatch")
            for env_name, field in snakedispatch_fields()
        ],
    )
    return "\n".join(lines)


if __name__ == "__main__":
    (ROOT / "compose/.env.example").write_text(generate_env())
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/configuration.md").write_text(generate_docs())
    logger.info("Generated compose/.env.example and docs/configuration.md")
