"""Carrier contexts, the decision model's questions, the written annotation and
the task that queues it."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy import select

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import Task, TaskStatus, User
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.jev import JevError
from pypsa_app.backend.services.charts import sector_annotation as module
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.sector_annotation import (
    BATCH,
    CarrierContext,
    annotate_sectors,
    annotation_current,
    build_questions,
    build_state,
    carrier_contexts,
    classify,
    describe,
)
from pypsa_app.backend.services.charts.sectors import SECTOR_OPTIONS
from pypsa_app.backend.tasks import annotations
from tests.helpers.git import mark_checkout
from tests.helpers.networks import add_record_network, sited_network
from tests.helpers.users import add_project

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

_CONFIG = ModelConfig(
    model="jev-1",
    api_key="sk-x",
    base_url="https://or.example/api/v1/",
    kind="decision",
)


def _record(tmp_path: Path) -> Path:
    record = tmp_path / str(uuid.uuid4())
    write_network_record(sited_network(), record)
    return record


def _by_name(contexts: list[CarrierContext]) -> dict[str, CarrierContext]:
    return {c.name: c for c in contexts}


def test_contexts_name_every_carrier_with_its_ports(tmp_path: Path) -> None:
    record = _record(tmp_path)
    contexts = carrier_contexts(record, record_profile(record))
    assert [c.name for c in contexts if c.is_bus] == ["AC", "H2"]
    by_name = _by_name(contexts)
    assert by_name["AC"].members == 3
    assert "electrolysis" in by_name["AC"].users
    electrolysis = by_name["electrolysis"]
    assert electrolysis.kinds == ("Link",)
    assert (electrolysis.inputs, electrolysis.outputs) == (("AC",), ("H2",))
    assert electrolysis.members == 1
    wind = by_name["wind"]
    assert wind.kinds == ("Generator",)
    assert wind.inputs == ("AC",)
    assert wind.outputs == ()
    # the three-port link draws AC and feeds AC and H2
    assert by_name["threeport"].outputs == ("AC", "H2")
    assert by_name["hydrogen storage"].kinds == ("Store",)
    # sorted after the bus carriers, no duplicates
    names = [c.name for c in contexts]
    assert names[2:] == sorted(names[2:])
    assert len(names) == len(set(names))


def test_descriptions_and_questions(tmp_path: Path) -> None:
    record = _record(tmp_path)
    contexts = carrier_contexts(record, record_profile(record))
    by_name = _by_name(contexts)
    assert describe(by_name["electrolysis"]) == (
        'Carrier "electrolysis": a Link carrier (1 member), from AC into H2.'
    )
    assert describe(by_name["wind"]).endswith("(1 member), on AC.")
    assert describe(by_name["AC"]).startswith(
        'Carrier "AC": a bus carrier, energy, 3 buses, used by '
    )
    questions = build_questions(contexts)
    assert list(questions) == [f"c{i}" for i in range(len(contexts))]
    first = questions["c0"]
    assert first.options == list(SECTOR_OPTIONS)
    assert first.instructions.endswith("Which sector does it belong to?")
    state = build_state(record_profile(record), contexts)
    assert "- AC: energy, 3 buses; used by" in state
    assert "- Hydrogen: hydrogen production" in state
    assert "main product" in state
    assert "- Other:" in state


def _answering(pick: Any, calls: list[dict[str, Any]]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        answers = {
            key: {
                "type": "choice",
                "choice": pick(key, question),
                "confidence": 0.95 if key != "c1" else 0.2,
                "probabilities": {pick(key, question): 0.9},
            }
            for key, question in body["questions"].items()
        }
        return httpx.Response(200, json={"answers": answers, "usage": {"cost": 0.01}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _sector_from_name(key: str, question: dict[str, Any]) -> str:
    text = question["instructions"]
    if '"H2"' in text or "hydrogen" in text or "electrolysis" in text:
        return "Hydrogen"
    if "wind" in text or "solar" in text:
        return "Power"
    return "Power" if "AC" in text else "Other"


async def test_a_choice_without_confidence_falls_back_to_its_probability() -> None:
    """The endpoint may leave `confidence` off; the chosen sector's share of
    the mass stands in, so the unsure listing still has a number to compare."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        answers = {
            key: {
                "type": "choice",
                "choice": "Hydrogen",
                "probabilities": {"Hydrogen": 0.4},
            }
            for key in body["questions"]
        }
        return httpx.Response(200, json={"answers": answers, "usage": {"cost": 0.01}})

    contexts = [
        CarrierContext(name="H2", kinds=("Bus",), members=1, inputs=(), outputs=())
    ]
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    choices, _cost = await classify(contexts, "state", _CONFIG, http=http)

    assert choices["H2"].confidence == pytest.approx(0.4)
    assert choices["H2"].probability == pytest.approx(0.4)


async def test_classify_batches_the_questions_and_sums_the_cost() -> None:
    contexts = [
        CarrierContext(
            name=f"c {i}", kinds=("Generator",), members=1, inputs=("AC",), outputs=()
        )
        for i in range(2 * BATCH + 15)
    ]
    calls: list[dict[str, Any]] = []
    async with _answering(lambda k, q: "Power", calls) as http:
        choices, cost = await classify(contexts, "state", _CONFIG, http=http)
    assert [len(call["questions"]) for call in calls] == [BATCH, BATCH, 15]
    assert all(call["state"] == "state" for call in calls)
    assert len(choices) == 2 * BATCH + 15
    assert choices["c 0"].sector == "Power"
    assert choices["c 0"].probability == 0.9
    assert cost == pytest.approx(0.03)


def test_annotate_writes_the_annotation_the_profile_reads(tmp_path: Path) -> None:
    record = _record(tmp_path)
    assert not annotation_current(record)
    calls: list[dict[str, Any]] = []
    annotation = annotate_sectors(
        record, _CONFIG, http=_answering(_sector_from_name, calls)
    )
    assert annotation.model == "jev-1"
    assert annotation.sectors["electrolysis"].sector == "Hydrogen"
    assert annotation.sectors["H2"].sector == "Hydrogen"
    assert annotation.cost == pytest.approx(0.01)
    # c1 is answered with low confidence: the second bus carrier
    assert annotation.unsure == ("H2",)
    assert annotation_current(record)
    profile = record_profile(record)
    assert profile.classified
    assert profile.carrier_sectors["electrolysis"] == "Hydrogen"
    assert profile.unsure == ("H2",)
    assert len(profile.carrier_sectors) == len(calls[0]["questions"])


def test_an_unreachable_decision_model_writes_nothing(tmp_path: Path) -> None:
    record = _record(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(JevError, match="HTTP 503"):
        annotate_sectors(record, _CONFIG, http=http)
    assert not annotation_current(record)
    assert not record_profile(record).classified


def test_an_answer_outside_the_sectors_writes_nothing(tmp_path: Path) -> None:
    record = _record(tmp_path)
    calls: list[dict[str, Any]] = []
    with pytest.raises(JevError, match="outside the questions"):
        annotate_sectors(
            record, _CONFIG, http=_answering(lambda k, q: "Widgets", calls)
        )
    assert not annotation_current(record)


@pytest.fixture
def app(app_factory):  # type: ignore[no-untyped-def]
    return app_factory()


@pytest.fixture
def project(app, db: Session) -> Project:  # type: ignore[no-untyped-def]
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    mark_checkout(project_dir(project))
    return project


def _entries(project: Project, rel: str) -> list[Any]:
    from pypsa_app.backend.services.networks.store import scan_project_networks

    return scan_project_networks(project, live=False).entries


def test_nothing_is_queued_without_a_decision_model(
    project: Project, db: Session
) -> None:
    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    assert annotations.queue_due_annotations(db, project, _entries(project, rel)) == 0
    assert db.scalar(select(Task)) is None


def test_a_record_is_queued_on_a_standalone_decision_connection(
    project: Project, db: Session
) -> None:
    """No chat key at all: the decision role's own key is enough."""
    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_API_KEY, "sk-dec")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    assert annotations.queue_due_annotations(db, project, _entries(project, rel)) == 1


def test_a_ready_record_is_queued_once_per_version(
    project: Project, db: Session
) -> None:
    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    entries = _entries(project, rel)
    assert annotations.queue_due_annotations(db, project, entries) == 1
    assert annotations.queue_due_annotations(db, project, entries) == 0
    (task,) = db.scalars(select(Task)).all()
    assert task.kind == "annotate"
    assert task.status is TaskStatus.QUEUED
    assert task.payload == {"project_id": str(project.id), "path": rel}
    assert task.label == "Classify carriers of a"
    assert task.idempotency_key is not None
    assert task.idempotency_key.startswith("network-annotate:")
    # an annotation for the current version makes the record no longer due
    calls: list[dict[str, Any]] = []
    annotate_sectors(
        project_dir(project) / rel, _CONFIG, http=_answering(_sector_from_name, calls)
    )
    task.status = TaskStatus.SUCCEEDED
    db.commit()
    assert annotations.queue_due_annotations(db, project, entries) == 0


def test_a_failed_classification_is_queued_again_after_a_while(
    project: Project, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    entries = _entries(project, rel)
    annotations.queue_due_annotations(db, project, entries)
    (task,) = db.scalars(select(Task)).all()
    task.status = TaskStatus.FAILED
    task.finished_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    # too soon: the failed task stands
    assert annotations.queue_due_annotations(db, project, entries) == 0
    monkeypatch.setattr(annotations, "RETRY_AFTER", annotations.RETRY_AFTER * 0)
    assert annotations.queue_due_annotations(db, project, entries) == 1
    kinds = sorted(t.status for t in db.scalars(select(Task)).all())
    assert kinds == [TaskStatus.FAILED, TaskStatus.QUEUED]


def test_the_task_body_refuses_without_a_decision_model(
    project: Project, db: Session
) -> None:
    from pypsa_app.backend.errors import DomainError
    from pypsa_app.backend.tasks.short_tasks import TASK_BODIES

    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    with pytest.raises(DomainError, match="no decision model is configured"):
        TASK_BODIES["annotate"]({"project_id": str(project.id), "path": rel})


def test_the_task_body_refuses_without_any_connection(
    project: Project, db: Session
) -> None:
    from pypsa_app.backend.errors import DomainError
    from pypsa_app.backend.tasks.short_tasks import TASK_BODIES

    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    with pytest.raises(DomainError, match="no decision connection is configured"):
        TASK_BODIES["annotate"]({"project_id": str(project.id), "path": rel})


def test_the_task_body_carries_the_decision_connection(
    project: Project, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.tasks.short_tasks import TASK_BODIES

    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_API_KEY, "sk-dec")
    runtime_settings.set_value(
        db, runtime_settings.KEY_DECISION_BASE_URL, "http://jev/v1"
    )
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    calls: list[dict[str, Any]] = []
    real = module.classify

    async def with_fake_http(contexts, state, config, *, http=None):  # type: ignore[no-untyped-def]
        assert config.api_key == "sk-dec"
        assert config.base_url == "http://jev/v1"
        return await real(
            contexts, state, config, http=_answering(_sector_from_name, calls)
        )

    monkeypatch.setattr(module, "classify", with_fake_http)
    result = TASK_BODIES["annotate"]({"project_id": str(project.id), "path": rel})
    assert result["carriers"] == len(calls[0]["questions"])


def test_the_task_body_classifies_through_the_decision_model(
    project: Project, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.tasks.short_tasks import TASK_BODIES

    rel = add_record_network(project, "nets/a.record", sited_network())
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    calls: list[dict[str, Any]] = []
    real = module.classify

    async def with_fake_http(contexts, state, config, *, http=None):  # type: ignore[no-untyped-def]
        assert config.model == "jev-1"
        assert config.kind == "decision"
        return await real(
            contexts, state, config, http=_answering(_sector_from_name, calls)
        )

    monkeypatch.setattr(module, "classify", with_fake_http)
    result = TASK_BODIES["annotate"]({"project_id": str(project.id), "path": rel})
    assert result["path"] == rel
    assert result["carriers"] == len(calls[0]["questions"])
    assert result["cost"] == pytest.approx(0.01)
    assert result["unsure"] == ["H2"]
    assert annotation_current(project_dir(project) / rel)
