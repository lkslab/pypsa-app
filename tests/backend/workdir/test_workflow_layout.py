"""parse_layout: the workflow's declared workdir-layout.yaml, as pure text parsing."""

import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Project
from pypsa_app.backend.workdir.layout import (
    LAYOUT_FILE,
    escape_pattern,
    parse_layout,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.tree import read_workflow_layout
from tests.support.settings import settings_override


def test_empty_file_is_a_declared_empty_layout() -> None:
    layout = parse_layout("")

    assert layout.pull is None
    assert layout.keep == []


def test_keep_only_file_leaves_pull_undeclared() -> None:
    layout = parse_layout("keep:\n  - /resources/\n  - /cutouts/\n")

    assert layout.pull is None
    assert layout.keep == ["/resources/", "/cutouts/"]


def test_pull_and_keep_are_read() -> None:
    layout = parse_layout("pull: [results/**]\nkeep: [/data/]\n")

    assert layout.pull == ["results/**"]
    assert layout.keep == ["/data/"]


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("pull: [unclosed", "workdir-layout.yaml is not valid YAML"),
        ("- a\n- b\n", "workdir-layout.yaml must be a mapping"),
        ("pul: [a]\n", "workdir-layout.yaml: unknown key 'pul'"),
        ("pull: results\n", "workdir-layout.yaml: 'pull' must be a list of strings"),
        ("keep: [a, 3]\n", "workdir-layout.yaml: 'keep' must be a list of strings"),
    ],
)
def test_malformed_file_is_a_422_naming_the_file_and_key(
    text: str, detail: str
) -> None:
    with pytest.raises(UnprocessableError) as exc:
        parse_layout(text)

    assert exc.value.status_code == 422
    assert exc.value.detail == detail


def test_escape_pattern_only_escapes_wildcard_paths() -> None:
    assert escape_pattern("results/a.nc") == "results/a.nc"
    assert escape_pattern("results/a[1].nc") == r"results/a\[1].nc"


@pytest.fixture
def workdir(tmp_path: Path) -> tuple[Project, Path]:
    settings_override(mode="server", projects_root=str(tmp_path / "projects"))
    project = Project(id=uuid.uuid4(), name="p")
    root = project_dir(project)
    root.mkdir(parents=True)
    return project, root


def test_absent_layout_file_reads_as_none(workdir: tuple[Project, Path]) -> None:
    project, _ = workdir

    assert read_workflow_layout(project) is None


def test_present_layout_file_is_parsed(workdir: tuple[Project, Path]) -> None:
    project, root = workdir
    (root / LAYOUT_FILE).write_text("keep: [a]\n")

    layout = read_workflow_layout(project)

    assert layout is not None
    assert layout.keep == ["a"]


def test_non_utf8_layout_file_is_a_422(workdir: tuple[Project, Path]) -> None:
    project, root = workdir
    (root / LAYOUT_FILE).write_bytes(b"\xff\xfe\x00bad")

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.status_code == 422
    assert exc.value.detail == "workdir-layout.yaml is not valid UTF-8"


def test_layout_file_as_a_directory_is_a_422(workdir: tuple[Project, Path]) -> None:
    project, root = workdir
    (root / LAYOUT_FILE).mkdir()

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.status_code == 422
    assert exc.value.detail == "workdir-layout.yaml cannot be read"


def test_layout_symlink_escaping_the_workdir_is_a_422_and_not_read(
    workdir: tuple[Project, Path], tmp_path: Path
) -> None:
    project, root = workdir
    outside = tmp_path / "secret.yaml"
    outside.write_text("SECRET_KEY: 1\n")
    (root / LAYOUT_FILE).symlink_to(outside)

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.status_code == 422
    assert "SECRET_KEY" not in exc.value.detail
    assert str(tmp_path) not in exc.value.detail


@pytest.mark.parametrize("target", [".git/config", "missing.yaml"])
def test_layout_symlink_to_a_hidden_or_dangling_target_is_a_422(
    workdir: tuple[Project, Path], target: str
) -> None:
    project, root = workdir
    (root / ".git").mkdir(exist_ok=True)
    (root / ".git" / "config").write_text("pull: [a]\n")
    (root / LAYOUT_FILE).symlink_to(root / target)

    with pytest.raises(UnprocessableError) as exc:
        read_workflow_layout(project)

    assert exc.value.status_code == 422
