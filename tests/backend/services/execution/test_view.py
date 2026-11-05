"""The exec view: `exec_payload` and `backends_payload`."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.services.execution.view import backends_payload, exec_payload
from pypsa_app.backend.settings import settings
from tests.support.settings import settings_override
from tests.support.users import admin_user


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


def test_exec_payload_is_none_when_exec_is_inactive() -> None:
    settings_override(mode="server", exec_runtime="disabled")

    assert exec_payload() is None


def test_exec_payload_carries_the_six_settings_fields() -> None:
    settings_override(
        mode="server",
        exec_runtime="unsafe-process",
        agent_exec_timeout=77,
        agent_dryrun_timeout=88,
        report_run_timeout=99,
    )

    payload = exec_payload()

    assert payload is not None
    assert set(payload) == {
        "python",
        "timeout",
        "output_cap",
        "default_repo_url",
        "dryrun_timeout",
        "report_run_timeout",
    }
    assert payload["python"] == settings.agent_exec_python
    assert payload["timeout"] == 77
    assert payload["output_cap"] == settings.agent_exec_output_cap
    assert payload["dryrun_timeout"] == 88
    assert payload["report_run_timeout"] == 99


def test_backends_payload_flags_the_default_backend(db: Session) -> None:
    db.add_all(
        [
            ComputeBackendRow(name="a-local", type=BackendType.LOCAL),
            ComputeBackendRow(
                name="b-cluster", type=BackendType.SLURM_SSH, is_default=True
            ),
        ]
    )
    db.commit()

    payload = backends_payload(db, admin_user(db).id)

    assert payload == [
        {"name": "a-local", "type": "local", "default": False},
        {"name": "b-cluster", "type": "slurm-ssh", "default": True},
    ]


def test_backends_payload_is_empty_for_an_unknown_user(db: Session) -> None:
    db.add(ComputeBackendRow(name="a-local", type=BackendType.LOCAL))
    db.commit()
    assert backends_payload(db, uuid.uuid4()) == []
