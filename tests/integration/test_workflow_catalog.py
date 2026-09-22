"""The curated workflow catalog over the public API: listing and workspace pins.

`GET /api/v1/workflows` and workspace creation share one resolver
(`resolve_workflow_selection`), so this suite exercises both the listing and
the pin a workspace creation request produces, without ever waiting for the
private `pypsa-eur` fork to actually clone (it never will on the test stack;
only the pin the app computes up front is asserted).
"""

from typing import Any

import httpx

from tests.integration.conftest import FIXTURE_WORKFLOW_URL


def test_catalog_lists_pypsa_eur(api: httpx.Client) -> None:
    """The seeded pypsa-eur entry names its fork and carries a resolvable pin."""
    listing = api.get("/api/v1/workflows/")
    assert listing.status_code == 200, listing.text
    body = listing.json()
    entries = body["entries"]
    pypsa_eur = next((e for e in entries if e["model"] == "pypsa-eur"), None)
    assert pypsa_eur is not None, entries
    assert pypsa_eur["repo_url"] == "https://github.com/lkslab/pypsa-eur"
    assert pypsa_eur["pinned_ref"]


def test_workspace_pins_catalog_model(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """Selecting a catalog id pins the fork's url and its catalog ref.

    The private fork never clones on the test stack, so this only asserts the
    pin `pin_workspace_workflow` writes synchronously, before the background
    clone even starts, never polling the workspace to `ready`.
    """
    listing = api.get("/api/v1/workflows/")
    assert listing.status_code == 200, listing.text
    pypsa_eur = next(e for e in listing.json()["entries"] if e["model"] == "pypsa-eur")

    created = api.post(
        f"/api/v1/projects/{project['id']}/workspace",
        json={"workflow": "pypsa-eur"},
    )
    assert created.status_code == 202, created.text

    status = api.get(f"/api/v1/projects/{project['id']}/workspace")
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["workflow_url"] == "https://github.com/lkslab/pypsa-eur"
    assert body["workflow_ref"] == pypsa_eur["pinned_ref"]


def test_workspace_pins_raw_fixture_url(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """An http(s) git URL passes through as-is, not just a catalog id."""
    created = api.post(
        f"/api/v1/projects/{project['id']}/workspace",
        json={"workflow": FIXTURE_WORKFLOW_URL},
    )
    assert created.status_code == 202, created.text

    status = api.get(f"/api/v1/projects/{project['id']}/workspace")
    assert status.status_code == 200, status.text
    assert status.json()["workflow_url"] == FIXTURE_WORKFLOW_URL


def test_workspace_rejects_unknown_model(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """A workflow that names neither a catalog id nor a git URL is a 422."""
    rejected = api.post(
        f"/api/v1/projects/{project['id']}/workspace",
        json={"workflow": "not-a-model"},
    )
    assert rejected.status_code == 422, rejected.text
    assert "pypsa-eur" in rejected.json()["detail"]


def test_workspace_default_is_the_fixture(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """An omitted `workflow` pins the stack's own default, the fixture url.

    `compose/compose.test.yaml` points `DEFAULT_WORKFLOW` at the fixture git
    server precisely so this, and every run suite that relies on the same
    default, never reaches GitHub.
    """
    created = api.post(f"/api/v1/projects/{project['id']}/workspace", json={})
    assert created.status_code == 202, created.text

    status = api.get(f"/api/v1/projects/{project['id']}/workspace")
    assert status.status_code == 200, status.text
    assert status.json()["workflow_url"] == FIXTURE_WORKFLOW_URL
