"""The workflow catalog listing endpoint.

Read-only: it maps the pure catalog plus settings.default_workflow to a
response, so the surface to check is the shape and the exact curated entry,
never a token value.
"""

from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.workflows import router as workflows_router
from pypsa_app.backend.workflow_catalog import CATALOG


def test_list_workflows_reports_the_curated_catalog_and_default(app_factory) -> None:
    app = app_factory((workflows_router, "/workflows"))
    client = TestClient(app)

    response = client.get("/workflows/")

    assert response.status_code == 200
    body = response.json()

    entry = CATALOG["pypsa-eur"]
    assert body["entries"] == [
        {
            "model": "pypsa-eur",
            "display_name": entry.display_name,
            "repo_url": "https://github.com/lkslab/pypsa-eur",
            "pinned_ref": entry.pinned_ref,
            "private": True,
        }
    ]
    assert body["default"] == "pypsa-eur"
    assert "token" not in response.text
