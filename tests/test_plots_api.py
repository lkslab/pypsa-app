"""`GET /plots/kinds` and `POST /plots/render`, the registry's two HTTP routes.

Authorization follows the network's project role exactly like the map
routes (`tests/test_map_metrics.py`, `tests/test_network_routes.py`): missing
and refused both read as 404. The render behavior itself (parity against
`n.statistics`) lives in `tests/test_plots_capacity.py`; this file is the
discovery payload plus the route's own guard rails - unknown kind, bad
params, network access, and the `needs_results` gate.
"""

from __future__ import annotations

import re
import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.plots import router as plots_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.models import Network, ProjectRole
from pypsa_app.backend.services.plots.service import plot_directive
from tests.helpers.networks import add_network, sited_network
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    authenticate_as,
    bearer_identity,
    credential_headers,
)

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((plots_router, "/plots"))


def _write_network(db: Session, tmp_path: Path) -> Network:
    """A network row, owned by a fresh throwaway project, backed by a real
    (unsolved) `sited_network()` record."""
    project = add_project(db, add_user(db))
    record_path = tmp_path / "records" / uuid.uuid4().hex
    record_path.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(sited_network(), record_path)
    return add_network(db, project, record_path=str(record_path))


# --- discovery ---------------------------------------------------------------


def test_discovery_lists_every_registered_kind(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/plots/kinds")

    assert res.status_code == 200, res.text
    names = {kind["name"] for kind in res.json()["kinds"]}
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


def test_discovery_params_include_a_chart_field_with_choices(
    app: FastAPI, db: Session
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/plots/kinds")

    for kind in res.json()["kinds"]:
        fields = {field["name"]: field for field in kind["params"]}
        assert fields["chart"]["role"] == "chart"
        assert fields["chart"]["type"] == "enum"
        assert set(fields["chart"]["choices"]) == set(kind["chart_types"])


def test_discovery_bus_carrier_param_carries_its_role(
    app: FastAPI, db: Session
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/plots/kinds")

    for kind in res.json()["kinds"]:
        if kind["name"] == "attribute":
            # Component-agnostic, not bus-scoped - carries no `bus_carrier`.
            continue
        fields = {field["name"]: field for field in kind["params"]}
        assert fields["bus_carrier"]["role"] == "bus_carrier"


# --- render guard rails --------------------------------------------------


def test_unknown_kind_is_404(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    authenticate_as(app, user)
    add_member(db, network.project, user, ProjectRole.VIEWER)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "no_such_kind", "network_id": str(network.id)},
    )

    assert res.status_code == 404, res.text


def test_unknown_param_name_is_422(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    authenticate_as(app, user)
    add_member(db, network.project, user, ProjectRole.VIEWER)

    res = TestClient(app).post(
        "/plots/render",
        json={
            "kind": "installed_capacity",
            "network_id": str(network.id),
            "params": {"bogus_field": 1},
        },
    )

    assert res.status_code == 422, res.text


def test_bad_enum_value_is_422(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    authenticate_as(app, user)
    add_member(db, network.project, user, ProjectRole.VIEWER)

    res = TestClient(app).post(
        "/plots/render",
        json={
            "kind": "installed_capacity",
            "network_id": str(network.id),
            "params": {"group_by": "nonsense"},
        },
    )

    assert res.status_code == 422, res.text


def test_unknown_network_id_is_404(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(uuid.uuid4())},
    )

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_network_in_a_project_the_user_has_no_role_on_is_404(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network = _write_network(db, tmp_path)
    stranger = add_user(db)
    authenticate_as(app, stranger)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_deleted_record_dir_is_404(app: FastAPI, db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    with new_session() as session:
        row = session.get(Network, network.id)
        shutil.rmtree(row.record_path)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"


def test_optimal_capacity_on_an_unsolved_record_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "optimal_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "The network has no optimization results"


def test_installed_capacity_on_an_unsolved_record_succeeds(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["kind"] == "installed_capacity"
    assert body["frame"]["columns"] == ["group", "value"]
    assert "title" not in body["option"]


# --- a bad driving field must not also fault the chart cross-check -----------


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("energy_balance", {"per": "not-a-real-per"}),
        ("transmission", {"value": "not-a-real-value"}),
        (
            "attribute",
            {"component": "Generator", "source": "p_nom", "over": "sideways"},
        ),
    ],
    ids=["energy_balance:per", "transmission:value", "attribute:over"],
)
def test_a_bad_driving_field_reports_only_its_own_error_not_chart_too(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    kind: str,
    params: dict[str, str],
) -> None:
    """A1: the `chart` field's cross-check reads its driving field
    (`per`/`value`/`over`) off `info.data`. When that field itself fails
    validation, `info.data` never carries a key for it - the buggy version
    fell back to a guessed default there and then judged whatever `chart`
    happened to be against it, piling a spurious `chart` complaint onto the
    real one (`{"per": "foo"}` used to 422 with "chart, per" instead of just
    "per").
    """
    user = add_user(db)
    network = _write_network(db, tmp_path)
    add_member(db, network.project, user, ProjectRole.VIEWER)
    authenticate_as(app, user)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": kind, "network_id": str(network.id), "params": params},
    )

    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert "chart" not in detail, detail


# --- scoped credential --------------------------------------------------------


def test_render_accepts_a_credential_for_the_networks_project(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = _write_network(db, tmp_path)
    owner = network.project.members[0].user
    bearer_identity(app, monkeypatch)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
        headers=credential_headers(owner, network.project),
    )

    assert res.status_code == 200, res.text


def test_render_hides_another_projects_network_from_a_credential(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = _write_network(db, tmp_path)
    owner = network.project.members[0].user
    mine = add_project(db, owner)
    bearer_identity(app, monkeypatch)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
        headers=credential_headers(owner, mine),
    )

    assert res.status_code == 404


# --- directive ---------------------------------------------------------------

_ATTR_PATTERN = re.compile(r'([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|(\S*))')
_UNESCAPE_PATTERN = re.compile(r'\\([\\"n])')


def _parse_directive(directive: str) -> dict[str, str]:
    """A minimal Python port of the frontend's `parseAttrs` (`directive-attrs.ts`),
    over a `::plot{...}` directive, so a round trip is proved rather than
    hand-computed."""
    assert directive.startswith("::plot{")
    assert directive.endswith("}")
    attrs: dict[str, str] = {}
    for match in _ATTR_PATTERN.finditer(directive[len("::plot{") : -1]):
        key, quoted, unquoted = match.groups()
        attrs[key] = (
            _UNESCAPE_PATTERN.sub(
                lambda m: "\n" if m.group(1) == "n" else m.group(1), quoted
            )
            if quoted is not None
            else unquoted
        )
    return attrs


def test_render_returns_a_directive_that_round_trips(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = _write_network(db, tmp_path)
    owner = network.project.members[0].user
    bearer_identity(app, monkeypatch)

    res = TestClient(app).post(
        "/plots/render",
        json={"kind": "installed_capacity", "network_id": str(network.id)},
        headers=credential_headers(owner, network.project),
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["frame"]["columns"] == ["group", "value"]
    attrs = _parse_directive(body["directive"])
    assert attrs["kind"] == "installed_capacity"
    assert attrs["network"] == str(network.id)
    assert attrs["group_by"] == body["params"]["group_by"]
    assert attrs["chart"] == body["params"]["chart"]
    # A None default is dropped, not rendered as the literal "None".
    assert "bus_carrier" not in attrs


def test_batch_items_carry_no_directive(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    network = _write_network(db, tmp_path)
    authenticate_as(app, network.project.members[0].user)

    res = TestClient(app).post(
        "/plots/batch",
        json={
            "specs": [
                {
                    "key": "a",
                    "kind": "installed_capacity",
                    "network_id": str(network.id),
                }
            ]
        },
    )

    assert res.status_code == 200, res.text
    assert "directive" not in res.json()["results"]["a"]["ok"]


def test_plot_directive_escapes_a_quote_in_a_param() -> None:
    network_id = uuid.uuid4()

    directive = plot_directive(
        "installed_capacity", network_id, {"bus_carrier": 'say "hi"'}
    )

    assert 'say \\"hi\\"' in directive
    attrs = _parse_directive(directive)
    assert attrs["network"] == str(network_id)
    assert attrs["bus_carrier"] == 'say "hi"'
