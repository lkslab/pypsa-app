"""The overlay: staging a bundle's files against the pinned commit, and
setting a provisioned checkout to exactly that set.

Staging is exercised over a real clone of a small repo built with
tests/helpers/git.py, with the fixture knowledge tree's `patched` payload
(a new rule plus a Snakefile patch). Application is exercised for the
round trip a study makes: stitched, replaced, taken off, and refused when
a hand edit sits on a stitched path.
"""

import json
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from pypsa_app.backend.referee.bundle import Bundle
from pypsa_app.backend.services.agent.overlay import (
    OverlayError,
    apply_overlay,
    empty_overlay,
    needs_overlay,
    read_applied,
    revert_overlay,
    stage_overlay,
)
from pypsa_app.backend.services.project_workdir import (
    create_session_dir,
    project_dir,
    session_files_dir,
)
from tests.helpers.git import MODEL_SNAKEFILE, clone_into, git, init_repo

KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

_FILES = {
    "Snakefile": MODEL_SNAKEFILE,
    "config/config.default.yaml": "solving:\n  options:\n    load_shedding: false\n",
    "scripts/solve.py": "shed = config['solving']['options']['load_shedding']\n",
    "data/minmax.csv": "country,carrier,min\n",
}


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(knowledge_root=KNOWLEDGE_ROOT)


def _user(db: Session) -> User:
    user = User(username=f"overlay-{uuid.uuid4().hex[:8]}")
    db.add(user)
    db.commit()
    return user


def _provisioned(db: Session, tmp_path: Path) -> Project:
    user = _user(db)
    repo = init_repo(tmp_path / "repo", _FILES)
    project = Project(name="p", path=None)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    project.workflow_url = str(repo)
    project.workflow_sha = clone_into(repo, project_dir(project))
    db.commit()
    return project


def _registered(db: Session, tmp_path: Path) -> Project:
    user = _user(db)
    repo = init_repo(tmp_path / "repo", _FILES)
    project = Project(name="p", path=str(repo))
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _bundle(
    *, methods: list[str] | None = None, changes: list[dict] | None = None
) -> Bundle:
    return Bundle.model_validate(
        {
            "schema_version": "1",
            "problem": "p",
            "model": "pypsa-eur",
            "version_anchor": {"ref": "abc123", "date": "2026-01-01"},
            "methods": methods or [],
            "iterations": [
                {"id": 1, "trigger": {"kind": "initial"}, "changes": changes or []}
            ],
        }
    )


def _code(file: str, content: str, *, kind: str = "code", **extra: str) -> dict:
    return {
        "kind": kind,
        "payload": {"file": file, "content": content, **extra},
        "justified_by": {
            "book": "generation_conversion",
            "card": "wind",
            "rung": "L4" if kind == "rule" else "L2",
        },
    }


def _codes(verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def _session(project: Project) -> uuid.UUID:
    """A session id with its dir created, the way the session route does."""
    session_id = uuid.uuid4()
    create_session_dir(project, session_id)
    return session_id


# --- staging ------------------------------------------------------------------


def test_needs_overlay_only_for_methods_or_non_config_changes() -> None:
    assert needs_overlay(_bundle()) is False
    assert needs_overlay(_bundle(methods=["flat"])) is True
    assert needs_overlay(_bundle(changes=[_code("scripts/x.py", "x = 1\n")])) is True


def test_stage_payload_new_file_and_patched_file(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(methods=["patched"]), KNOWLEDGE_ROOT
    )

    assert not verdict.failed
    assert "overlay-staged" in _codes(verdict, "pass")
    assert list(overlay.files) == ["Snakefile", "rules/patched.smk"]
    snakefile = overlay.files["Snakefile"]
    assert snakefile.mode == "modified"
    assert snakefile.content == MODEL_SNAKEFILE + '\ninclude: "rules/patched.smk"\n'
    rule = overlay.files["rules/patched.smk"]
    assert rule.mode == "added"
    assert rule.origin == "methods/patched/payload"
    assert "rule patched:" in rule.content
    # Nothing touched the tree or the real index.
    assert git("status", "--porcelain", cwd=project_dir(project)) == ""
    assert overlay.texts()["rules/patched.smk"] == rule.content
    assert len(overlay.digest()) == 64


def test_stage_stale_patch_fails_naming_the_patch(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A payload whose patch does not fit the pinned commit is the drift
    oracle: a fail naming the patch, never a half-applied overlay."""
    user = _user(db)
    repo = init_repo(tmp_path / "repo", {**_FILES, "Snakefile": "rule other:\n"})
    project = Project(name="p", path=None)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    project.workflow_sha = clone_into(repo, project_dir(project))
    db.commit()
    session_id = _session(project)

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(methods=["patched"]), KNOWLEDGE_ROOT
    )

    fails = [f for f in verdict.findings if f.code == "payload-stale"]
    assert len(fails) == 1
    assert "0001-snakefile-include.patch" in fails[0].msg
    assert "rules/patched.smk" in overlay.files
    assert "Snakefile" not in overlay.files


def test_stage_shared_payload_applies_once(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(methods=["patched", "shared"]), KNOWLEDGE_ROOT
    )

    assert not verdict.failed
    assert "payload-shared" in _codes(verdict, "pass")
    assert list(overlay.files) == ["Snakefile", "rules/patched.smk"]


def test_stage_missing_tree_and_prose_entries(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)

    _overlay, verdict = stage_overlay(
        project, session_id, _bundle(methods=["no-tree", "prose-code"]), KNOWLEDGE_ROOT
    )

    assert "payload-missing" in _codes(verdict, "fail")


def test_stage_bundle_code_rule_and_data_changes(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)
    files = session_files_dir(project, session_id)
    files.mkdir()
    (files / "minmax.csv").write_text("country,carrier,min\nES,solar,76000\n")
    changes = [
        _code("data/custom.py", "def extra(n, snapshots):\n    pass\n"),
        _code(
            "rules/extra.smk",
            "rule extra:\n    shell: 'true'\n",
            kind="rule",
            rule_name="extra",
        ),
        {
            "kind": "data",
            "payload": {"target": "data/minmax.csv", "source": "minmax.csv"},
            "justified_by": {
                "book": "generation_conversion",
                "card": "wind",
                "rung": "L3",
            },
        },
    ]

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(changes=changes), None
    )

    assert not verdict.failed, verdict.fail_lines()
    assert list(overlay.files) == [
        "data/custom.py",
        "data/minmax.csv",
        "rules/extra.smk",
    ]
    assert overlay.files["data/custom.py"].mode == "added"
    assert overlay.files["data/custom.py"].origin == "1/0"
    assert overlay.files["data/minmax.csv"].mode == "modified"
    assert overlay.files["data/minmax.csv"].content.endswith("ES,solar,76000\n")


def test_stage_refuses_diffs_missing_rules_bad_paths_and_missing_sources(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)
    changes = [
        _code(
            "scripts/a.py",
            "--- a/scripts/a.py\n+++ b/scripts/a.py\n@@ -1 +1 @@\n-x\n+y\n",
        ),
        _code(
            "rules/b.smk",
            "rule other:\n    shell: 'true'\n",
            kind="rule",
            rule_name="b",
        ),
        _code("../escape.py", "x = 1\n"),
        _code(".pypsa-app/x.py", "x = 1\n"),
        {
            "kind": "data",
            "payload": {"target": "data/minmax.csv", "source": "../../tracker.yaml"},
            "justified_by": {
                "book": "generation_conversion",
                "card": "wind",
                "rung": "L3",
            },
        },
    ]

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(changes=changes), None
    )

    fails = _codes(verdict, "fail")
    assert fails.count("diff-payload") == 1
    assert fails.count("rule-name-missing") == 1
    assert fails.count("overlay-path-refused") == 2
    assert fails.count("data-source-missing") == 1
    assert overlay.files == {}


def test_stage_bundle_change_shadows_a_payload_file(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)
    own = _code(
        "rules/patched.smk",
        "rule patched:\n    shell: 'mine'\n",
        kind="rule",
        rule_name="patched",
    )

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(methods=["patched"], changes=[own]), KNOWLEDGE_ROOT
    )

    assert "overlay-shadowed" in _codes(verdict, "warn")
    assert overlay.files["rules/patched.smk"].origin == "1/0"
    assert "'mine'" in overlay.files["rules/patched.smk"].content


def test_stage_registered_project_reports_the_refusal(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _registered(db, tmp_path)
    session_id = _session(project)

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(methods=["patched"]), KNOWLEDGE_ROOT
    )

    assert "overlay-registered-project" in _codes(verdict, "fail")
    assert len(overlay.files) == 2
    # Staged against HEAD, since a registered project carries no pin.
    assert overlay.sha == git("rev-parse", "HEAD", cwd=project_dir(project))


def test_stage_without_a_checkout_skips(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    user = _user(db)
    project = Project(name="p", path=None)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    session_id = _session(project)

    overlay, verdict = stage_overlay(
        project, session_id, _bundle(methods=["patched"]), KNOWLEDGE_ROOT
    )

    assert overlay.empty
    assert "no-model-checkout" in _codes(verdict, "skip")
    assert not verdict.failed


# --- application --------------------------------------------------------------


def _staged(project: Project, session_id, **kwargs):
    overlay, verdict = stage_overlay(
        project, session_id, _bundle(**kwargs), KNOWLEDGE_ROOT
    )
    assert not verdict.failed, verdict.fail_lines()
    return overlay


def test_apply_then_empty_restores_the_pristine_tree(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)
    workdir = project_dir(project)
    overlay = _staged(project, session_id, methods=["patched"])

    applied = apply_overlay(project, overlay)

    assert [f.path for f in applied.files] == ["Snakefile", "rules/patched.smk"]
    assert (workdir / "rules" / "patched.smk").is_file()
    assert (workdir / "Snakefile").read_text() == overlay.files["Snakefile"].content
    record = json.loads((workdir / ".pypsa-app" / "overlay.json").read_text())
    assert record["digest"] == overlay.digest()
    assert read_applied(project) == applied
    assert {
        line.strip() for line in git("status", "--porcelain", cwd=workdir).splitlines()
    } == {"M Snakefile", "?? rules/"}

    apply_overlay(project, empty_overlay(overlay.sha))

    assert (workdir / "Snakefile").read_text() == MODEL_SNAKEFILE
    assert not (workdir / "rules").exists()
    assert read_applied(project) is None
    assert git("status", "--porcelain", cwd=workdir) == ""


def test_apply_replaces_a_previous_overlay_keeping_shared_files(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A path both overlays carry with the same bytes is left alone (its
    mtime must not trigger snakemake reruns); the rest is swapped."""
    project = _provisioned(db, tmp_path)
    session_id = _session(project)
    workdir = project_dir(project)
    first = _staged(project, session_id, methods=["patched"])
    apply_overlay(project, first)
    rule_mtime = (workdir / "rules" / "patched.smk").stat().st_mtime_ns
    second = _staged(
        project,
        session_id,
        methods=["patched"],
        changes=[_code("scripts/extra.py", "x = 1\n")],
    )

    apply_overlay(project, second)

    assert (workdir / "rules" / "patched.smk").stat().st_mtime_ns == rule_mtime
    assert (workdir / "scripts" / "extra.py").read_text() == "x = 1\n"
    third = _staged(project, session_id, changes=[_code("scripts/extra.py", "x = 2\n")])

    apply_overlay(project, third)

    assert (workdir / "Snakefile").read_text() == MODEL_SNAKEFILE
    assert not (workdir / "rules").exists()
    assert (workdir / "scripts" / "extra.py").read_text() == "x = 2\n"
    applied = read_applied(project)
    assert applied is not None
    assert [f.path for f in applied.files] == ["scripts/extra.py"]


def test_apply_refuses_to_clobber_a_hand_edit(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)
    session_id = _session(project)
    workdir = project_dir(project)
    overlay = _staged(project, session_id, methods=["patched"])
    apply_overlay(project, overlay)
    (workdir / "rules" / "patched.smk").write_text("rule patched:\n    shell: 'x'\n")

    with pytest.raises(
        OverlayError, match=r"overlay-tree-modified: 'rules/patched\.smk'"
    ):
        apply_overlay(project, empty_overlay(overlay.sha))
    with pytest.raises(OverlayError, match="overlay-tree-modified"):
        revert_overlay(project)

    # The edit is still there, and so is the record.
    assert (workdir / "rules" / "patched.smk").read_text().endswith("'x'\n")
    assert read_applied(project) is not None

    # An overlay writing exactly the edited bytes adopts the edit.
    adopted = _staged(
        project,
        session_id,
        methods=["patched"],
        changes=[
            _code(
                "rules/patched.smk",
                "rule patched:\n    shell: 'x'\n",
                kind="rule",
                rule_name="patched",
            )
        ],
    )
    apply_overlay(project, adopted)
    assert read_applied(project).files[1].origin == "1/0"


def test_apply_refuses_an_unrecorded_file_in_the_way(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A file at an overlay path that is neither pristine nor recorded was
    put there by someone else; it is never overwritten silently."""
    project = _provisioned(db, tmp_path)
    session_id = _session(project)
    workdir = project_dir(project)
    (workdir / "rules").mkdir()
    (workdir / "rules" / "patched.smk").write_text("theirs\n")
    overlay = _staged(project, session_id, methods=["patched"])

    with pytest.raises(OverlayError, match="overlay-tree-modified"):
        apply_overlay(project, overlay)

    (workdir / "Snakefile").write_text(MODEL_SNAKEFILE + "\n# hand edit\n")
    (workdir / "rules" / "patched.smk").unlink()
    with pytest.raises(OverlayError, match="'Snakefile'"):
        apply_overlay(project, overlay)


def test_apply_refuses_a_registered_project_and_a_missing_checkout(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    registered = _registered(db, tmp_path)
    with pytest.raises(OverlayError, match="registered"):
        apply_overlay(registered, empty_overlay(""))

    user = _user(db)
    bare = Project(name="bare", path=None)
    bare.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(bare)
    db.commit()
    db.refresh(bare)
    with pytest.raises(OverlayError, match="workspace not ready"):
        apply_overlay(bare, empty_overlay(""))


def test_revert_overlay_is_a_no_op_on_a_pristine_tree(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project = _provisioned(db, tmp_path)

    revert_overlay(project)

    assert read_applied(project) is None
    assert git("status", "--porcelain", cwd=project_dir(project)) == ""
