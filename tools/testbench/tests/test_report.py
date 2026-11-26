"""Tests for the batch manifest and the index page."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from testbench.client import TokenTotals
from testbench.evals.instance import AppFingerprint
from testbench.evals.outcome import InterviewRow, Summary
from testbench.evals.report import (
    BatchManifest,
    now,
    read_manifest,
    render_index,
    write_index,
    write_manifest,
)

if TYPE_CHECKING:
    from pathlib import Path


def _summary() -> Summary:
    project_id, session_id, report_id = uuid4(), uuid4(), uuid4()
    rows = [
        InterviewRow(
            name="b-concept-merit",
            kind="concept",
            status="complete",
            turns_used=3,
            wall_seconds=90.0,
            tokens=TokenTotals(input=1000, output=200),
            project_id=project_id,
            session_id=session_id,
            report_id=report_id,
            figures=0,
            custom_figures=2,
            must_not_hits=1,
            error=None,
        ),
        InterviewRow(
            name="b-app-import",
            kind="app",
            status="infra",
            turns_used=0,
            wall_seconds=2.0,
            tokens=TokenTotals(),
            project_id=None,
            session_id=None,
            report_id=None,
            figures=0,
            custom_figures=0,
            must_not_hits=0,
            error="ConnectError('refused')",
        ),
    ]
    return Summary(
        batch="b",
        interviews={r.name: r.status for r in rows},
        counts={"complete": 1, "infra": 1},
        tokens=TokenTotals(input=1000, output=200),
        sim_tokens=TokenTotals(),
        rows=rows,
    )


def test_manifest_round_trips(tmp_path: Path) -> None:
    manifest = BatchManifest(
        batch="b",
        started_at=now(),
        kinds=["concept"],
        launched=True,
        app=AppFingerprint(
            sha="abc",
            dirty=False,
            alembic_revision="0035",
            knowledge_sha=None,
            static_built=True,
        ),
        assistant_models=["m"],
        port_at_run=8123,
    )
    write_manifest(tmp_path, manifest)
    assert read_manifest(tmp_path) == manifest


def test_index_links_every_interview_into_the_app(tmp_path: Path) -> None:
    summary = _summary()
    manifest = BatchManifest(batch="b", started_at=now(), sim_model="sim-x")
    page = render_index(summary, manifest, "http://127.0.0.1:8123")
    row = summary.rows[0]
    project = f"http://127.0.0.1:8123/projects/{row.project_id}"
    assert f'href="{project}">chat' in page
    assert f'href="{project}/figures">figures' in page
    assert f'href="{project}/reports/{row.report_id}">project report' in page
    assert f'href="{project}/context/{row.session_id}">context' in page
    assert "must-not x1" in page
    assert "no project" in page
    assert "ConnectError" in page
    assert "sim-x" in page

    path = write_index(tmp_path, summary, manifest, "http://127.0.0.1:8123")
    assert path.name == "index.html"
    assert path.read_text() == page
