"""`pypsa-app manage publish-all` backfills every provisioned project's snapshot."""

from __future__ import annotations

import shutil

import pytest
from click.testing import CliRunner

from pypsa_app.backend.models import Project
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.cli import main
from tests.support.hubstore import moto_bucket
from tests.support.settings import settings_override
from tests.support.workdir import materialize, put_file


@pytest.fixture
def world(store_env, monkeypatch: pytest.MonkeyPatch):
    settings_override(mode="server")
    db, _user, project = store_env
    put_file(project, "results/out.csv", b"a,b\n1,2\n")
    for _ in moto_bucket(monkeypatch):
        yield db, project


def _publish_all():
    return CliRunner().invoke(main, ["manage", "publish-all"])


def test_the_first_run_publishes_version_one_per_project(world) -> None:
    db, first = world
    second = Project(name="q", workflow_sha="a" * 40)
    db.add(second)
    db.commit()
    materialize(second)
    put_file(second, "results/out.csv", b"c\n")

    result = _publish_all()

    assert result.exit_code == 0, result.output
    assert f"{first.id}: published version 1" in result.output
    assert f"{second.id}: published version 1" in result.output


def test_a_second_run_reports_unchanged(world) -> None:
    _db, project = world
    _publish_all()

    result = _publish_all()

    assert result.exit_code == 0, result.output
    assert f"{project.id}: unchanged" in result.output


def test_a_project_without_a_workdir_is_skipped(world) -> None:
    _db, project = world
    shutil.rmtree(project_dir(project))

    result = _publish_all()

    assert result.exit_code == 0, result.output
    assert str(project.id) not in result.output


def test_a_failure_is_printed_and_exits_non_zero(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project = world

    def boom(*_a, **_k):
        msg = "bucket down"
        raise RuntimeError(msg)

    monkeypatch.setattr(hub, "publish_project", boom)

    result = _publish_all()

    assert result.exit_code != 0
    assert f"{project.id}: failed: bucket down" in result.output
