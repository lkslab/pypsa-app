"""parse_layout: the workflow's declared pypsa-app.yaml, as pure text parsing."""

import pytest

from pypsa_app.backend.services.projects.layout import (
    WorkflowLayoutError,
    escape_pattern,
    parse_layout,
)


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
        ("pull: [unclosed", "pypsa-app.yaml is not valid YAML"),
        ("- a\n- b\n", "pypsa-app.yaml must be a mapping"),
        ("pul: [a]\n", "pypsa-app.yaml: unknown key 'pul'"),
        ("pull: results\n", "pypsa-app.yaml: 'pull' must be a list of strings"),
        ("keep: [a, 3]\n", "pypsa-app.yaml: 'keep' must be a list of strings"),
    ],
)
def test_malformed_file_is_a_422_naming_the_file_and_key(
    text: str, detail: str
) -> None:
    with pytest.raises(WorkflowLayoutError) as exc:
        parse_layout(text)

    assert exc.value.status_code == 422
    assert exc.value.detail == detail


def test_escape_pattern_only_escapes_wildcard_paths() -> None:
    assert escape_pattern("results/a.nc") == "results/a.nc"
    assert escape_pattern("results/a[1].nc") == r"results/a\[1].nc"
