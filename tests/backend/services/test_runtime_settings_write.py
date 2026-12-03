"""The settings write service: layered values, refusals, storage and the view."""

import json
import logging

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentModel, RuntimeSetting
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.settings import settings
from tests.support.settings import settings_override

ACTOR = "tester"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


def _rows(db: Session) -> dict[str, str]:
    return {r.key: r.value for r in db.query(RuntimeSetting).all()}


def test_override_wins_over_default(db: Session) -> None:
    runtime_settings.write(db, {"files_inline_fetch_mib": 99}, actor=ACTOR)

    assert settings.files_inline_fetch_mib == 99
    assert json.loads(_rows(db)["files_inline_fetch_mib"]) == 99
    assert db.get(RuntimeSetting, "files_inline_fetch_mib").updated_by == ACTOR


def test_report_carries_the_class(db: Session) -> None:
    report = runtime_settings.write(
        db, {"files_inline_fetch_mib": 99, "worker_runs": 3}, actor=ACTOR
    )

    assert report.changed == {
        "files_inline_fetch_mib": "live",
        "worker_runs": "restart",
    }


def test_env_pins_over_an_override_and_refuses_the_write(db: Session) -> None:
    settings_override(files_inline_fetch_mib=11)

    with pytest.raises(
        UnprocessableError, match="files_inline_fetch_mib: pinned"
    ) as exc:
        runtime_settings.write(db, {"files_inline_fetch_mib": 99}, actor=ACTOR)

    assert exc.value.detail.startswith("files_inline_fetch_mib: ")
    assert "FILES_INLINE_FETCH_MIB" in exc.value.detail
    assert settings.files_inline_fetch_mib == 11
    assert _rows(db) == {}


def test_stored_override_is_ignored_under_a_pin(db: Session) -> None:
    runtime_settings.write(db, {"files_inline_fetch_mib": 99}, actor=ACTOR)
    settings_override(files_inline_fetch_mib=11)

    runtime_settings.reload(db)

    assert settings.files_inline_fetch_mib == 11


def test_value_equal_to_default_clears_the_row(db: Session) -> None:
    runtime_settings.write(db, {"files_inline_fetch_mib": 99}, actor=ACTOR)
    default = settings.model_fields["files_inline_fetch_mib"].default

    runtime_settings.write(db, {"files_inline_fetch_mib": default}, actor=ACTOR)

    assert _rows(db) == {}
    assert settings.files_inline_fetch_mib == default


def test_unset_deletes_the_row(db: Session) -> None:
    runtime_settings.write(db, {"files_inline_fetch_mib": 99}, actor=ACTOR)

    runtime_settings.unset(db, "files_inline_fetch_mib", actor=ACTOR)

    assert _rows(db) == {}
    assert settings.files_inline_fetch_mib != 99


@pytest.mark.parametrize(
    ("edits", "field", "reason"),
    [
        ({"worker_runs": "many"}, "worker_runs", "integer"),
        ({"mode": "server"}, "mode", "set only by the environment at startup"),
        ({"nope": 1}, "nope", "unknown setting"),
        ({"oidc_only": True}, "oidc_only", "OIDC_ONLY requires"),
    ],
)
def test_refused_writes_name_the_field_and_store_nothing(
    db: Session, edits: dict[str, object], field: str, reason: str
) -> None:
    before = settings.model_dump()

    with pytest.raises(UnprocessableError) as exc:
        runtime_settings.write(db, edits, actor=ACTOR)

    assert exc.value.detail.startswith(f"{field}: ")
    assert reason in exc.value.detail
    assert _rows(db) == {}
    assert settings.model_dump() == before


def test_a_refused_edit_stores_none_of_the_batch(db: Session) -> None:
    with pytest.raises(UnprocessableError):
        runtime_settings.write(
            db, {"files_inline_fetch_mib": 99, "mode": "server"}, actor=ACTOR
        )

    assert _rows(db) == {}


def test_out_of_scope_write_is_refused(db: Session) -> None:
    with pytest.raises(UnprocessableError, match="upstream_url: a local-mode"):
        runtime_settings.write(db, {"upstream_url": "http://up.example"}, actor=ACTOR)


def test_list_dict_and_int_round_trip(db: Session) -> None:
    models = {"explore": "model-a", "plan": "model-b"}
    runtime_settings.write(
        db,
        {"agent_subagent_models": models, "files_inline_fetch_mib": 123},
        actor=ACTOR,
    )

    loaded = runtime_settings.load_overrides(db)
    assert loaded == {"agent_subagent_models": models, "files_inline_fetch_mib": 123}
    runtime_settings.reload(db)
    assert settings.agent_subagent_models == models
    assert settings.files_inline_fetch_mib == 123


def test_audit_record_has_actor_and_field_but_no_value(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        runtime_settings.write(db, {"agent_llm_api_key": "sk-secret-1"}, actor=ACTOR)
        runtime_settings.unset(db, "agent_llm_api_key", actor=ACTOR)

    records = [r for r in caplog.records if r.name == AUDIT_LOGGER]
    assert [r.event for r in records] == ["settings.set", "settings.unset"]
    assert records[0].actor == ACTOR
    assert records[0].field == "agent_llm_api_key"
    assert records[0].editable == "live"
    assert "sk-secret-1" not in caplog.text


def test_base_url_change_wipes_the_catalogue_in_the_same_commit(db: Session) -> None:
    db.add(AgentModel(id="m1", is_default=True))
    db.commit()

    runtime_settings.write(
        db, {"agent_llm_base_url": "http://other.example/v1"}, actor=ACTOR
    )

    assert db.query(AgentModel).count() == 0
    assert settings.agent_llm_base_url == "http://other.example/v1"


def test_load_overrides_skips_bad_rows(db: Session) -> None:
    db.add_all(
        [
            RuntimeSetting(key="files_inline_fetch_mib", value="42"),
            RuntimeSetting(key="mode", value='"server"'),
            RuntimeSetting(key="ghost", value="1"),
            RuntimeSetting(key="worker_runs", value="{not json"),
        ]
    )
    db.commit()

    assert runtime_settings.load_overrides(db) == {"files_inline_fetch_mib": 42}


def test_describe_reports_every_field(db: Session) -> None:
    settings_override(worker_runs=2)
    runtime_settings.write(
        db, {"files_inline_fetch_mib": 99, "worker_tasks": 5}, actor=ACTOR
    )

    views = {v.name: v for v in runtime_settings.describe()}

    assert list(views) == list(settings.model_fields)
    ttl = views["files_inline_fetch_mib"]
    assert (ttl.value, ttl.source, ttl.editable, ttl.pinned) == (
        99,
        "override",
        "live",
        False,
    )
    assert ttl.default == settings.model_fields["files_inline_fetch_mib"].default
    assert ttl.scope == "both"
    runs = views["worker_runs"]
    assert (runs.source, runs.pinned, runs.editable) == ("env", True, "restart")
    assert views["mode"].editable == "boot"
    tasks = views["worker_tasks"]
    assert (tasks.source, tasks.pending_restart) == ("override", True)
    assert views["files_inline_fetch_mib"].pending_restart is False
