"""list_workflow_configs: pure discovery of a workflow clone's own config files."""

from pathlib import Path

from pypsa_app.backend.services.agent.workflow_configs import list_workflow_configs


def test_lists_nested_and_top_level_config_yamls(tmp_path: Path) -> None:
    (tmp_path / "config" / "test").mkdir(parents=True)
    (tmp_path / "config" / "test" / "config.validator.yaml").write_text("a: 1\n")
    (tmp_path / "config" / "config.default.yaml").write_text("a: 1\n")
    (tmp_path / "config.yaml").write_text("a: 1\n")

    configs = list_workflow_configs(tmp_path)

    assert configs == [
        "config.yaml",
        "config/config.default.yaml",
        "config/test/config.validator.yaml",
    ]


def test_includes_yml_extension_too(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yml").write_text("a: 1\n")
    (tmp_path / "config2.yml").write_text("a: 1\n")

    configs = list_workflow_configs(tmp_path)

    assert configs == ["config/config.yml", "config2.yml"]


def test_excludes_dot_segment_directories(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("a: 1\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").touch()
    (tmp_path / ".git" / "config.yaml").write_text("a: 1\n")
    (tmp_path / "config" / ".snakemake").mkdir()
    (tmp_path / "config" / ".snakemake" / "hidden.yaml").write_text("a: 1\n")

    configs = list_workflow_configs(tmp_path)

    assert configs == ["config/config.yaml"]


def test_excludes_non_config_yamls_outside_config_dir(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("a: 1\n")
    (tmp_path / "environment.yaml").write_text("a: 1\n")
    (tmp_path / "foo").mkdir()
    (tmp_path / "foo" / "bar.yaml").write_text("a: 1\n")

    configs = list_workflow_configs(tmp_path)

    assert configs == ["config/config.yaml"]


def test_empty_workdir_returns_empty_list(tmp_path: Path) -> None:
    assert list_workflow_configs(tmp_path) == []


def test_results_are_sorted_and_deduplicated(tmp_path: Path) -> None:
    (tmp_path / "config" / "b").mkdir(parents=True)
    (tmp_path / "config" / "a.yaml").write_text("a: 1\n")
    (tmp_path / "config" / "b" / "c.yaml").write_text("a: 1\n")

    configs = list_workflow_configs(tmp_path)

    assert configs == sorted(configs)
    assert len(configs) == len(set(configs))


def test_no_result_escapes_the_root(tmp_path: Path) -> None:
    """A config entry that is itself a symlink pointing outside the root
    still lists under its own root-relative name: the returned string is
    always a lexical child of the root, never absolute or `..`-prefixed."""
    outside = tmp_path / "outside_configs"
    outside.mkdir(exist_ok=True)
    (outside / "config.yaml").write_text("a: 1\n")
    workdir = tmp_path / "workdir"
    (workdir / "config").mkdir(parents=True)
    (workdir / "config" / "linked.yaml").symlink_to(outside / "config.yaml")

    configs = list_workflow_configs(workdir)

    assert configs == ["config/linked.yaml"]
    for entry in configs:
        assert not Path(entry).is_absolute()
        assert ".." not in Path(entry).parts
