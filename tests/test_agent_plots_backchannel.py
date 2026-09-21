"""The agent's plot back channel: discovery and render over a turn token.

Mirrors `tests/test_network_query.py`'s HTTP fixtures. The render route also
has to produce a `directive` string in the frontend's `::plot{...}` grammar
(`frontend/app/src/features/reports/doc/directive-attrs.ts`); `_parse_attrs`
below is a small Python port of that file's `parseAttrs` regex, used to prove
a round trip rather than hand-computing escaped strings.
"""

import re
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import Network, Project, ProjectMember, ProjectRole, User
from pypsa_app.backend.services.plots.service import plot_directive
from pypsa_app.backend.services.record import write_network_record
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn
from tests.helpers.networks import sited_network

pytestmark = pytest.mark.prefect

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

_ATTR_PATTERN = re.compile(r'([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|(\S*))')
_UNESCAPE_PATTERN = re.compile(r'\\([\\"n])')


def _unescape(raw: str) -> str:
    return _UNESCAPE_PATTERN.sub(
        lambda m: "\n" if m.group(1) == "n" else m.group(1), raw
    )


def _parse_directive(directive: str) -> dict[str, str]:
    """A minimal Python port of `parseAttrs`, over a `::plot{...}` directive."""
    assert directive.startswith("::plot{")
    assert directive.endswith("}")
    inner = directive[len("::plot{") : -1]
    attrs: dict[str, str] = {}
    for match in _ATTR_PATTERN.finditer(inner):
        key, quoted, unquoted = match.group(1), match.group(2), match.group(3)
        attrs[key] = _unescape(quoted) if quoted is not None else unquoted
    return attrs


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _add_user(db: Session) -> User:
    from pypsa_app.backend.models import UserRole, UserStatus

    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


def _add_network_with_record(
    db: Session, project: Project, tmp_path: Path, *, name: str = "net"
) -> Network:
    record_path = tmp_path / "records" / uuid.uuid4().hex
    write_network_record(sited_network(), record_path)
    network = Network(
        project_id=project.id,
        name=name,
        filename=f"{name}.nc",
        record_path=str(record_path),
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    return network


def _render(
    agent_client: TestClient,
    token: str,
    kind: str,
    network_id: uuid.UUID,
    params: dict[str, object] | None = None,
):
    body: dict[str, object] = {"kind": kind, "network_id": str(network_id)}
    if params is not None:
        body["params"] = params
    return agent_client.post(
        f"{AGENT_PREFIX}/plots/render",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


# --- discovery ---------------------------------------------------------------


def test_kinds_lists_every_registered_kind(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = agent_client.get(
        f"{AGENT_PREFIX}/plots/kinds", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200, r.text
    names = {kind["name"] for kind in r.json()["kinds"]}
    assert names == {
        "installed_capacity",
        "optimal_capacity",
        "expanded_capacity",
        "capex",
        "energy_balance",
        "transmission",
        "marginal_price",
        "attribute",
    }


# --- render --------------------------------------------------------------


def test_render_installed_capacity_returns_frame_and_directive(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _render(agent_client, token, "installed_capacity", network.id)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "installed_capacity"
    assert body["frame"]["columns"] == ["group", "value"]

    directive = body["directive"]
    attrs = _parse_directive(directive)
    assert attrs["kind"] == "installed_capacity"
    assert attrs["network"] == str(network.id)
    assert attrs["group_by"] == body["params"]["group_by"]
    assert attrs["chart"] == body["params"]["chart"]
    # `bus_carrier` defaults to `None` - dropped rather than rendered as the
    # literal string "None", which would 404 as an unknown carrier if the
    # model pasted the directive back verbatim.
    assert "bus_carrier" not in attrs


def test_plot_directive_escapes_a_quote_in_a_param() -> None:
    """`plot_directive` is unit-tested directly here: a real record's params
    are validated against each kind's own model (e.g. `bus_carrier` must name
    a carrier that actually exists), so there is no way to drive a quote into
    a param through the render endpoint itself - the escaping is exercised at
    the function that formats the directive.
    """
    network_id = uuid.uuid4()

    directive = plot_directive(
        "installed_capacity", network_id, {"bus_carrier": 'say "hi"'}
    )

    assert 'say \\"hi\\"' in directive
    attrs = _parse_directive(directive)
    assert attrs["kind"] == "installed_capacity"
    assert attrs["network"] == str(network_id)
    assert attrs["bus_carrier"] == 'say "hi"'


def test_render_unknown_kind_is_404(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _render(agent_client, token, "no_such_kind", network.id)

    assert r.status_code == 404, r.text


def test_render_bad_param_is_422(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _render(
        agent_client,
        token,
        "installed_capacity",
        network.id,
        params={"group_by": "nonsense"},
    )

    assert r.status_code == 422, r.text


def test_render_network_outside_project_is_404(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    other_project = _add_project(db, user)
    network = _add_network_with_record(db, other_project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _render(agent_client, token, "installed_capacity", network.id)

    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Network not found"


def test_render_missing_record_is_404(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = Network(
        project_id=project.id,
        name="gone",
        filename="gone.nc",
        record_path=str(tmp_path / "does-not-exist"),
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    token, _session = mint_turn(db, user, project)

    r = _render(agent_client, token, "installed_capacity", network.id)

    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Network not found"
