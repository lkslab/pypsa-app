"""Copying a project for a session fork: rows, id remapping and files."""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    BoardEntry,
    EntryOrigin,
    NetworkSourceVerdict,
    ProjectRole,
    Report,
    ReportCell,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.services.projects import fork
from pypsa_app.backend.services.projects.fork import IdMap
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.workdir.paths import (
    app_dir,
    project_dir,
    read_project_identity,
)
from tests.support.settings import settings_override
from tests.support.users import add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture
def db(engine_db: Session) -> Session:
    return engine_db


def test_idmap_remaps_ids_inside_json() -> None:
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    id_map = IdMap()
    id_map.add(old, new)
    value = {"a": [f"see /p/{old}/x", 3, None], "b": {"c": old}}
    assert id_map.remap(value) == {"a": [f"see /p/{new}/x", 3, None], "b": {"c": new}}
    assert id_map.get(old) == new
    assert id_map.get(str(uuid.uuid4())) is None
    # Entries added after a remap are picked up.
    other_old, other_new = str(uuid.uuid4()), str(uuid.uuid4())
    id_map.add(other_old, other_new)
    assert id_map.remap(other_old) == other_new
    assert IdMap().remap({"x": "y"}) == {"x": "y"}


def _source(db: Session, tmp_path: Path):
    settings_override(mode="server", projects_root=str(tmp_path / "p"))
    owner = add_user(db)
    source = create_project(db, owner, "src", description="d")
    source.workflow_url = "https://example.org/wf.git"
    source.workflow_ref = "main"
    source.workflow_sha = "a" * 40
    source.workflow_error = "boom"
    source.instance_visible = True
    db.commit()
    return owner, source


def test_copy_project_copies_rows_with_remapped_ids(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    other = add_user(db)
    report = Report(
        project_id=source.id,
        name="r",
        slug="r",
        markdown=f"project {source.id}",
    )
    db.add(report)
    db.flush()
    report.cells = [
        ReportCell(
            position=0,
            hash="h",
            code="c",
            outputs=[{"url": f"/projects/{source.id}/reports/{report.id}"}],
        )
    ]
    message_id = uuid.uuid4()
    entry = BoardEntry(
        project_id=source.id,
        scope_kind="report",
        scope_id=str(report.id),
        position=0,
        slug="s",
        definition={"p": str(source.id)},
        origin=EntryOrigin.ADDED,
    )
    db.add_all(
        [
            entry,
            NetworkSourceVerdict(
                project_id=source.id,
                path="a.nc",
                size=1,
                mtime_ns=2,
                kind=VerdictKind.FAILED,
                origin=SourceOrigin.UPLOAD,
            ),
        ]
    )
    db.flush()
    seeded = IdMap()
    seeded.add(str(message_id), str(uuid.uuid4()))

    copy, id_map = fork.copy_project(db, source, other, id_map=seeded)

    assert id_map is seeded
    assert copy.id != source.id
    assert copy.forked_from_id == source.id
    assert copy.path is None
    assert copy.name == "src (fork)"
    assert not copy.name_is_default
    assert not copy.instance_visible
    assert (copy.description, copy.workflow_url, copy.workflow_ref) == (
        "d",
        "https://example.org/wf.git",
        "main",
    )
    assert (copy.workflow_sha, copy.workflow_error) == ("a" * 40, "boom")
    assert [(m.user_id, m.role) for m in copy.members] == [
        (other.id, ProjectRole.OWNER)
    ]
    assert id_map.get(str(source.id)) == str(copy.id)

    (new_report,) = db.scalars(select(Report).where(Report.project_id == copy.id))
    assert new_report.id != report.id
    assert id_map.get(str(report.id)) == str(new_report.id)
    assert new_report.markdown == f"project {copy.id}"
    (cell,) = new_report.cells
    assert cell.outputs == [{"url": f"/projects/{copy.id}/reports/{new_report.id}"}]
    assert not new_report.runs

    (new_entry,) = db.scalars(
        select(BoardEntry).where(BoardEntry.project_id == copy.id)
    )
    assert new_entry.id != entry.id
    assert id_map.get(str(entry.id)) == str(new_entry.id)
    assert new_entry.scope_id == str(new_report.id)
    assert new_entry.definition == {"p": str(copy.id)}
    assert new_entry.message_id is None
    verdicts = db.scalars(
        select(NetworkSourceVerdict).where(NetworkSourceVerdict.project_id == copy.id)
    ).all()
    assert [(v.path, v.kind, v.origin) for v in verdicts] == [
        ("a.nc", VerdictKind.FAILED, SourceOrigin.UPLOAD)
    ]
    # The source keeps its own rows.
    assert db.scalar(select(Report).where(Report.project_id == source.id)) is report
    assert owner.id != other.id


def test_copy_project_keeps_the_fork_name_within_the_column(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    source.name = "x" * 255

    copy, _ = fork.copy_project(db, source, owner)

    assert copy.name == "x" * 248 + " (fork)"
    assert len(copy.name) == 255


def test_copy_project_leaves_the_board_entry_message_unset(
    db: Session, tmp_path: Path
) -> None:
    owner, source = _source(db, tmp_path)
    session = AgentSession(user_id=owner.id, project_id=source.id)
    db.add(session)
    db.flush()
    old_msg = AgentMessage(session_id=session.id, role="user")
    new_msg = AgentMessage(session_id=session.id, role="user")
    db.add_all([old_msg, new_msg])
    db.flush()
    db.add(
        BoardEntry(
            project_id=source.id,
            scope_kind="network",
            scope_id="n",
            position=0,
            origin=EntryOrigin.ADDED,
            message_id=old_msg.id,
        )
    )
    db.flush()
    id_map = IdMap()
    id_map.add(str(old_msg.id), str(new_msg.id))

    copy, _ = fork.copy_project(db, source, owner, id_map=id_map)

    entry = db.scalar(select(BoardEntry).where(BoardEntry.project_id == copy.id))
    assert entry is not None
    assert entry.message_id is None


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_copy_project_files_and_isolation(db: Session, tmp_path: Path) -> None:
    owner, source = _source(db, tmp_path)
    src_dir = project_dir(source)
    (src_dir / "Snakefile").write_text("rule a: pass")
    (src_dir / "results").mkdir()
    (src_dir / "results" / "out.txt").write_text("x")
    (src_dir / "link").symlink_to("Snakefile")
    _git(src_dir, "init", "-q")
    _git(src_dir, "add", "Snakefile")
    _git(src_dir, "commit", "-qm", "init")
    kept, dropped = uuid.uuid4(), uuid.uuid4()
    new_session = uuid.uuid4()
    for sid in (kept, dropped):
        (app_dir(source) / "sessions" / str(sid)).mkdir(parents=True)
        (app_dir(source) / "sessions" / str(sid) / "n.txt").write_text(str(sid))

    copy, _ = fork.copy_project(db, source, owner)
    fork.copy_project_files(source, copy, session_ids={kept: new_session})

    dest = project_dir(copy)
    assert dest != src_dir
    assert (dest / "Snakefile").read_text() == "rule a: pass"
    assert (dest / "results" / "out.txt").read_text() == "x"
    assert (dest / "link").is_symlink()
    assert _git(dest, "log", "--format=%H") == _git(src_dir, "log", "--format=%H")
    assert read_project_identity(dest) == copy.id
    assert json.loads((app_dir(copy) / "project.json").read_text()) == {
        "project_id": str(copy.id)
    }
    sessions = sorted(p.name for p in (app_dir(copy) / "sessions").iterdir())
    assert sessions == [str(new_session)]
    assert (app_dir(copy) / "sessions" / str(new_session) / "n.txt").read_text() == str(
        kept
    )

    # Isolation: writes in the copy and extra board rows stay in the copy.
    (dest / "only-in-copy.txt").write_text("y")
    db.add(
        BoardEntry(
            project_id=copy.id,
            scope_kind="network",
            scope_id="n",
            position=0,
            origin=EntryOrigin.ADDED,
        )
    )
    db.flush()
    assert not (src_dir / "only-in-copy.txt").exists()
    assert (
        db.scalar(select(BoardEntry).where(BoardEntry.project_id == source.id)) is None
    )


def test_copy_project_files_removes_partial_dest_on_failure(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, source = _source(db, tmp_path)
    (project_dir(source) / "a.txt").write_text("x")
    (project_dir(source) / "b.txt").write_text("y")
    copy, _ = fork.copy_project(db, source, owner)
    real_copy2 = shutil.copy2
    calls: list[object] = []

    def copy_once_then_fail(src: str, dst: str, **kwargs: bool) -> object:
        if calls:
            msg = "disk full"
            raise OSError(msg)
        calls.append(src)
        return real_copy2(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copy2", copy_once_then_fail)
    with pytest.raises(OSError, match="disk full"):
        fork.copy_project_files(source, copy, session_ids={})
    assert not project_dir(copy).exists()
