"""Generate .env.example and markdown docs from Pydantic settings."""

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from pypsa_app.backend.settings import DERIVED_DATABASE_URL, Settings

ROOT = Path(__file__).parent.parent
logger = logging.getLogger(__name__)

# Values that make the generated env example describe a server deployment
# that actually boots, overriding whatever the field's code default is. Each
# key is always rendered uncommented with this value; every other field keeps
# the commenting and default-value rules below.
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
    # The database_url sentinel is an implementation detail, not a value a
    # deployment should ever set; render it blank too.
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
            if field.description:
                lines.append(f"# {field.description}")
            if name in SERVER_TEMPLATE:
                # The template values make the file describe a server
                # deployment that boots, whatever the field's code default is.
                val: str | None = SERVER_TEMPLATE[name]
                prefix = ""
            else:
                val = format_val(field.default)
                prefix = "# " if is_commented(field) else ""
            lines += [f"{prefix}{name.upper()}={val or ''}", ""]
    return "\n".join(lines) + DOCKER_VARS


def generate_docs() -> str:
    lines = [
        "# Configuration Reference",
        "",
        "Environment variables for PyPSA App.",
        "",
    ]
    for cat, fields in grouped_fields().items():
        lines += [
            f"## {cat}",
            "",
            "| Variable | Description | Default | Mode |",
            "|----------|-------------|---------|------|",
        ]
        for name, field in fields:
            val = format_val(field.default)
            default_str = "-" if val is None else f"`{val}`"
            mode = "server" if get_extra(field, "server_only") else "both"
            lines.append(
                f"| `{name.upper()}` | {field.description or ''} "
                f"| {default_str} | {mode} |"
            )
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    (ROOT / "compose/.env.example").write_text(generate_env())
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/configuration.md").write_text(generate_docs())
    logger.info("Generated compose/.env.example and docs/configuration.md")
