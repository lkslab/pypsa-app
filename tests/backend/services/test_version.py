"""`version_response`: the bootstrap payload on both modes."""

from pathlib import Path

import pypsa
import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.services.version import version_response
from tests.support.agent_llm import seed_agent_models
from tests.support.pixi import write_fake_pixi
from tests.support.settings import settings_override


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_mode_reports_version_mode_and_closed_capabilities(db: Session) -> None:
    response = version_response(db)

    assert response.version == __version__
    assert response.pypsa_version == pypsa.__version__
    assert response.mode == "local"
    assert response.auth_enabled is False
    assert response.auth.enabled is False
    assert response.auth.password_login_enabled is True
    assert response.auth.setup_required is False
    assert response.sharing.instance_visible is False
    assert response.sharing.member_lookup is False
    assert response.agent == "unconfigured"
    assert response.agent_models == []


def test_server_mode_reports_auth_and_sharing_settings(db: Session) -> None:
    settings_override(
        mode="server",
        sharing_instance_visible_enabled=True,
        sharing_member_lookup_enabled=False,
    )
    seed_agent_models(db, "m1")

    response = version_response(db)

    assert response.mode == "server"
    assert response.auth_enabled is True
    assert response.auth.enabled is True
    assert response.sharing.instance_visible is True
    assert response.sharing.member_lookup is False
    assert response.agent == "ready"
    assert response.agent_models == ["m1"]


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_pixi_available_follows_pixi_path(db: Session, tmp_path: Path) -> None:
    settings_override(mode="local", pixi_path=str(write_fake_pixi(tmp_path)))
    assert version_response(db).pixi_available is True

    settings_override(mode="local", pixi_path=str(tmp_path / "no-pixi"))
    assert version_response(db).pixi_available is False


def test_billing_follows_the_setting(db: Session) -> None:
    settings_override(mode="server", billing_enabled=False)
    assert version_response(db).billing is False

    settings_override(mode="server", billing_enabled=True)
    assert version_response(db).billing is True
