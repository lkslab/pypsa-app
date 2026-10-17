"""Dump the FastAPI OpenAPI spec to the repo-root openapi.json.

The frontend types are generated from the union of every router, but no single
mode mounts them all. Auth, feedback, admin and (with an issuer, client id and
secret) OIDC mount when `auth_enabled`; `projects.local_router` when `is_local`;
runs when `runs_enabled`; the agent when `is_local or agent_enabled`; settings
always. So the spec is built by merging a server-mode app with a local-mode one.
No socket is bound and no external service is contacted, the apps
are only imported and asked for their schema.

Run after changing backend routes/schemas, then regenerate the frontend types
from the FILE (not a live server), from frontend/app/:
    npx --yes --package typescript@5.9.3 --package openapi-typescript@7.13.0
        openapi-typescript ../../openapi.json -o src/lib/api/schema.d.ts
"""

import json
import logging
import tempfile
from pathlib import Path
from typing import Any

from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import Settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Explicit configs, not the developer .env, so the dump is deterministic.
Settings.model_config["env_file"] = None

# Its mere existence, not its content, is what makes the server-mode app
# mount the runs router the same way a real deployment's BACKENDS_FILE would
# (`Settings.runs_enabled`). The content is never parsed here.
_tmp_dir = tempfile.TemporaryDirectory()
_backends_file = Path(_tmp_dir.name) / "backends.yaml"
_backends_file.write_text("backends: []\n")

# Placeholder values, nothing connects while reading the schema.
_SERVER = Settings(
    mode="server",
    database_url="postgresql://dummy:dummy@localhost:5432/dummy",
    redis_url="redis://localhost:6379/0",
    backends_file=str(_backends_file),
    agent_service_url="http://agent:8000",
    agent_app_url="http://api:8000",
    agent_service_secret="dummy-spec-dump-secret",  # noqa: S106
    session_secret_key="dummy-spec-dump-secret",  # noqa: S106
    oidc_issuer_url="https://idp.example.invalid",
    oidc_client_id="dummy-spec-dump",
    oidc_client_secret="dummy-spec-dump",  # noqa: S106
)
_LOCAL = Settings(mode="local")


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> None:
    """Add paths and schemas from extra that base does not already carry."""
    for path, item in extra.get("paths", {}).items():
        base["paths"].setdefault(path, item)
    base_schemas = base.setdefault("components", {}).setdefault("schemas", {})
    for name, schema in extra.get("components", {}).get("schemas", {}).items():
        base_schemas.setdefault(name, schema)


spec = create_app(_SERVER).openapi()
_merge(spec, create_app(_LOCAL).openapi())

# Pin the version, the setuptools_scm dev version changes every commit and only
# churns the diff. The frontend types don't use it.
spec["info"]["version"] = "0"

out = Path(__file__).parent.parent / "openapi.json"
out.write_text(json.dumps(spec, indent=1, sort_keys=True) + "\n")
logger.info("Wrote %s (%d paths)", out, len(spec["paths"]))

_tmp_dir.cleanup()
