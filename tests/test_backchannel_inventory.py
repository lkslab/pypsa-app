"""The private backchannel surface is an inventory, not an open set.

`docs/threat-model.md` lists every route under
`pypsa_app.backend.api.routes.agent.backchannel` with the reason it is private.
This test diffs that table against the routes a server-mode app mounts, so a
route cannot be added or dropped without touching the doc.
"""

import re
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI

from pypsa_app.backend.auth.credentials import SCOPED_CREDENTIAL_ROUTE
from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import Settings

THREAT_MODEL = Path(__file__).parent.parent / "docs" / "threat-model.md"
BACKCHANNEL_MODULE = "pypsa_app.backend.api.routes.agent.backchannel"
INVENTORY_HEADING = "## Backchannel inventory"

DRIFT_HINT = (
    "The backchannel route set no longer matches the inventory in "
    "docs/threat-model.md. Per the convergence rule, a new agent need goes on "
    "the public API as a SCOPED_CREDENTIAL_ROUTE route; a private backchannel "
    "route needs a row in the inventory table saying why the public API cannot "
    "serve it, and a removed route needs its row deleted."
)


@pytest.fixture(scope="module")
def server_app() -> FastAPI:
    # Same construction as scripts/dump_openapi.py: nothing connects.
    with tempfile.TemporaryDirectory() as tmp:
        backends = Path(tmp) / "backends.yaml"
        backends.write_text("backends: []\n")
        settings = Settings(
            _env_file=None,
            mode="server",
            database_url="postgresql://dummy:dummy@localhost:5432/dummy",
            redis_url="redis://localhost:6379/0",
            backends_file=str(backends),
            agent_service_url="http://agent:8000",
            agent_app_url="http://api:8000",
            agent_service_secret="dummy-inventory-secret",  # noqa: S106
            session_secret_key="dummy-inventory-secret",  # noqa: S106
        )
        return create_app(settings)


def _mounted_backchannel(app: FastAPI) -> list:
    """Effective route contexts whose endpoint lives in the backchannel package."""
    found = []
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is None:
            continue
        found.extend(
            c
            for c in contexts()
            if c.endpoint is not None
            and c.endpoint.__module__.startswith(BACKCHANNEL_MODULE)
        )
    return found


def _documented_routes() -> set[tuple[str, str]]:
    """`(METHOD, full mounted path)` pairs from the inventory table."""
    text = THREAT_MODEL.read_text()
    assert INVENTORY_HEADING in text, f"{INVENTORY_HEADING!r} missing from the doc"
    section = text.split(INVENTORY_HEADING, 1)[1]
    section = re.split(r"^## ", section, maxsplit=1, flags=re.MULTILINE)[0]
    rows: set[tuple[str, str]] = set()
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not line.lstrip().startswith("|"):
            continue
        method, path = (c.strip("`") for c in cells[:2])
        if method in {"Method", ""} or set(method) <= {"-", ":"}:
            continue
        rows.add((method, path))
    return rows


def test_inventory_matches_mounted_routes(server_app: FastAPI) -> None:
    mounted = {
        (method, c.path)
        for c in _mounted_backchannel(server_app)
        for method in c.methods - {"HEAD"}
    }
    documented = _documented_routes()
    assert mounted, "no backchannel routes mounted; the enumeration is broken"
    assert mounted == documented, (
        f"{DRIFT_HINT}\n"
        f"mounted but undocumented: {sorted(mounted - documented)}\n"
        f"documented but not mounted: {sorted(documented - mounted)}"
    )


def test_no_backchannel_route_is_scoped_credential_marked(
    server_app: FastAPI,
) -> None:
    marked = [
        c.path
        for c in _mounted_backchannel(server_app)
        if (c.openapi_extra or {}).get("x-scoped-credential")
        == SCOPED_CREDENTIAL_ROUTE["x-scoped-credential"]
    ]
    assert not marked, (
        f"Backchannel routes carry the scoped-credential marker: {marked}. "
        "A marked route belongs on the public API (docs/threat-model.md, "
        "convergence rule)."
    )
