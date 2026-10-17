"""Generate .env.example and markdown docs from Pydantic settings.

Renders four settings classes: the app's own `Settings` (grouped by its
per-field `category`), `runner.settings.VmSettings` under one `VM host`
heading with `VM_<FIELD>` names, `runner.exechost.settings.ExecHostSettings`
under one `Exec host` heading with `EXEC_HOST_<FIELD>` names (`EXEC_RUNTIME`
for `runtime`), and `agent.settings.AgentSettings` under one `Agent service`
heading with `AGENT_<FIELD>` names. The last three sections render every line
commented, since each configures a separate process (or, for `VmSettings`, a
surface set through compose's own `environment:` blocks rather than a dotenv
file), not the app's own env file. An exec-host variable the app section
already renders (`EXEC_RUNTIME`, `EXEC_HOST_SECRET`, which must match the exec
host's own) is not repeated.
"""

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from agent.settings import AgentSettings
from pypsa_app.backend.settings import DERIVED_DATABASE_URL, Settings
from runner.exechost.settings import ExecHostSettings
from runner.settings import VmSettings

ROOT = Path(__file__).parent.parent
logger = logging.getLogger(__name__)

VM_HEADING = "VM host"
EXEC_HOST_HEADING = "Exec host"
AGENT_SERVICE_HEADING = "Agent service"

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
    """AgentSettings fields as (env name, field), AGENT_-prefixed."""
    return [
        (f"AGENT_{name.upper()}", field)
        for name, field in AgentSettings.model_fields.items()
    ]


def exec_host_fields() -> list[tuple[str, FieldInfo]]:
    """ExecHostSettings fields as (env name, field), EXEC_HOST_-prefixed.

    `runtime` is `EXEC_RUNTIME`. Names the app's `Settings` already renders
    (it shares `EXEC_RUNTIME` and `EXEC_HOST_SECRET` with the exec host) are
    left out, so each variable appears once.
    """
    fields = []
    for name, field in ExecHostSettings.model_fields.items():
        env_name = "EXEC_RUNTIME" if name == "runtime" else f"EXEC_HOST_{name.upper()}"
        if env_name.lower() not in Settings.model_fields:
            fields.append((env_name, field))
    return fields


def vm_fields() -> list[tuple[str, FieldInfo]]:
    """VmSettings fields as (env name, field), VM_-prefixed."""
    return [
        (f"VM_{name.upper()}", field) for name, field in VmSettings.model_fields.items()
    ]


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
        (VM_HEADING, vm_fields()),
        (EXEC_HOST_HEADING, exec_host_fields()),
        (AGENT_SERVICE_HEADING, agent_service_fields()),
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
            "(read from the app's own env file); `vm` marks a variable read "
            "directly by `runner.settings.VmSettings` (`VM_` prefix), shared by "
            "the exec host and the agent; `exec-host` "
            "marks a variable read by the separate exec host process "
            "(`EXEC_HOST_` prefix), which alone runs jobs and tool calls; "
            "`agent` marks a variable read by the separate agent service "
            "(`AGENT_` prefix). None of these is set through the app's own "
            "env file."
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
        VM_HEADING,
        [(env_name, field, "vm") for env_name, field in vm_fields()],
    )
    lines += render_doc_section(
        EXEC_HOST_HEADING,
        [(env_name, field, "exec-host") for env_name, field in exec_host_fields()],
    )
    lines += render_doc_section(
        AGENT_SERVICE_HEADING,
        [(env_name, field, "agent") for env_name, field in agent_service_fields()],
    )
    return "\n".join(lines)


if __name__ == "__main__":
    (ROOT / "compose/.env.example").write_text(generate_env())
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/configuration.md").write_text(generate_docs())
    logger.info("Generated compose/.env.example and docs/configuration.md")
