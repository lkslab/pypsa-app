"""Config and run entries: validation, the handle's reader, the file-listing CLI."""

import hashlib
import shutil
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from knowledge import KnowledgeError, Registry
from knowledge.runs import (
    ConfigEntry,
    Estimate,
    RunEntry,
    RunFile,
    config_status,
    main,
    solved_files,
)
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge

SHA = "a" * 64
ROOT: dict[str, Any] = {
    "id": "r",
    "title": "R",
    "description": "d",
    "countries": 1,
    "regions": 2,
    "resolution": "hourly",
    "sectors": ["power"],
    "foresight": "overnight",
    "horizons": [2030],
    "carbon": "none",
}
CHANGE = {"key": "run.name", "value": "v", "why": "own folder"}
PROPOSED = {"config": "c", "weather_year": 2013, "status": "proposed"}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    return root


def _write(tree: Path, rel: str, doc: dict[str, Any]) -> None:
    (tree / "models" / "alpha" / rel).write_text(yaml.safe_dump(doc))


# --- validation -------------------------------------------------------------------


def test_a_root_config_needs_every_summary_field() -> None:
    with pytest.raises(ValidationError, match="regions, carbon"):
        ConfigEntry(**{**ROOT, "regions": None, "carbon": None})


def test_a_root_config_has_no_changes() -> None:
    with pytest.raises(ValidationError, match="no changes"):
        ConfigEntry(**ROOT, changes=[CHANGE])


def test_a_variation_needs_changes_and_no_config_mapping() -> None:
    base = {"id": "v", "title": "V", "description": "d", "based_on": "r"}

    with pytest.raises(ValidationError, match="needs changes"):
        ConfigEntry(**base)
    with pytest.raises(ValidationError, match="no config mapping"):
        ConfigEntry(**base, changes=[CHANGE], config={"a": 1})
    assert ConfigEntry(**base, changes=[CHANGE]).countries is None


def test_unknown_keys_are_refused() -> None:
    with pytest.raises(ValidationError, match="perspective"):
        ConfigEntry(**ROOT, perspective="investor")


def test_a_solved_run_needs_files_and_a_date() -> None:
    files = [{"path": "results/r/networks/solved_2030.nc", "size": 1, "sha256": SHA}]
    run = {"id": "r", "config": "r", "weather_year": 2013, "status": "solved"}

    with pytest.raises(ValidationError, match="files and a solved date"):
        RunEntry(**run, solved=date(2026, 12, 1))
    with pytest.raises(ValidationError, match="files and a solved date"):
        RunEntry(**run, files=files)
    assert RunEntry(**run, files=files, solved=date(2026, 12, 1)).horizons == []


def test_a_proposed_run_has_no_files() -> None:
    files = [{"path": "p", "size": 1, "sha256": SHA}]

    with pytest.raises(ValidationError, match="no files"):
        RunEntry(id="r", config="r", weather_year=2013, status="proposed", files=files)


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, "g" * 64])
def test_a_file_digest_is_64_lower_case_hex(digest: str) -> None:
    with pytest.raises(ValidationError, match="sha256"):
        RunFile(path="p", size=1, sha256=digest)


def test_config_status_is_derived_from_its_runs() -> None:
    def run(status: str) -> RunEntry:
        return RunEntry(id="r", config="c", weather_year=2013, status=status)

    assert config_status([]) == "proposed"
    assert config_status([run("proposed")]) == "proposed"
    assert config_status([run("proposed"), run("solving")]) == "solving"
    solved = RunEntry(
        id="s",
        config="c",
        weather_year=2013,
        status="solved",
        solved=date(2026, 12, 1),
        files=[RunFile(path="p", size=1, sha256=SHA)],
    )
    assert config_status([run("solving"), solved]) == "solved"


# --- the handle -------------------------------------------------------------------


def test_the_handle_lists_configs_and_runs_by_id() -> None:
    handle = fixture_knowledge()

    assert [c.id for c in handle.configs()] == ["alpha-base", "alpha-variant"]
    assert [r.id for r in handle.runs()] == ["alpha-base", "alpha-variant"]
    run = handle.run("alpha-base")
    assert (run.config, run.weather_year, run.horizons) == ("alpha-base", 2013, [2030])
    assert run.solved == date(2026, 12, 1)


def test_a_variation_inherits_what_it_leaves_unset() -> None:
    variant = fixture_knowledge().config("alpha-variant")

    assert variant.based_on == "alpha-base"
    assert (variant.countries, variant.regions) == (2, 5)
    assert variant.horizons == [2030, 2040]
    assert variant.provides == ["system-cost"]
    assert variant.estimate == Estimate(cpu_hours=8, wall_hours=2)
    assert variant.limitations == []
    assert variant.config == {}


def test_a_root_config_comes_back_as_written() -> None:
    handle = fixture_knowledge()

    assert handle.config("alpha-base") == handle.configs()[0]


def test_without_a_model_there_are_no_configs_or_runs() -> None:
    handle = fixture_knowledge(None)

    assert handle.configs() == []
    assert handle.runs() == []
    with pytest.raises(KnowledgeError, match="No config 'alpha-base' in no model"):
        handle.config("alpha-base")


@pytest.mark.parametrize("slug", ["nope", "../configs/alpha-base", "/etc/passwd"])
def test_an_unknown_or_escaping_slug_raises(slug: str) -> None:
    with pytest.raises(KnowledgeError, match="No run"):
        fixture_knowledge().run(slug)


def test_an_entry_whose_id_is_not_its_file_name_raises(tree: Path) -> None:
    _write(tree, "runs/renamed.yaml", {**PROPOSED, "id": "other"})

    with pytest.raises(KnowledgeError, match="'runs/renamed' has id 'other'"):
        Registry.open(tree).knowledge("alpha").runs()


def test_a_variation_of_a_variation_raises(tree: Path) -> None:
    _write(
        tree,
        "configs/second.yaml",
        {
            "id": "second",
            "title": "S",
            "description": "d",
            "based_on": "alpha-variant",
            "changes": [CHANGE],
        },
    )

    with pytest.raises(KnowledgeError, match="itself a variation"):
        Registry.open(tree).knowledge("alpha").config("second")


def test_an_invalid_entry_names_the_card_and_field(tree: Path) -> None:
    _write(tree, "runs/bad.yaml", {**PROPOSED, "id": "bad", "weather_year": "x"})

    with pytest.raises(KnowledgeError, match="'runs/bad' is invalid at weather_year"):
        Registry.open(tree).knowledge("alpha").run("bad")


# --- the file listing -------------------------------------------------------------


def test_solved_files_hashes_each_solved_network_by_horizon(tmp_path: Path) -> None:
    networks = tmp_path / "results" / "r" / "networks"
    networks.mkdir(parents=True)
    for name, body in [
        ("solved_2040.nc", b"later"),
        ("solved_2030.nc", b"abc"),
        ("solved_2030_old.nc", b"x"),
        ("composed_2030.nc", b"y"),
    ]:
        (networks / name).write_bytes(body)

    files = solved_files(tmp_path, "r")

    assert files == [
        RunFile(
            path="results/r/networks/solved_2030.nc",
            horizon=2030,
            size=3,
            sha256=hashlib.sha256(b"abc").hexdigest(),
        ),
        RunFile(
            path="results/r/networks/solved_2040.nc",
            horizon=2040,
            size=5,
            sha256=hashlib.sha256(b"later").hexdigest(),
        ),
    ]


def test_the_cli_prints_a_files_block_a_run_entry_accepts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    networks = tmp_path / "results" / "r" / "networks"
    networks.mkdir(parents=True)
    (networks / "solved_2030.nc").write_bytes(b"abc")

    assert main(["--root", str(tmp_path), "--run", "r"]) == 0
    block = yaml.safe_load(capsys.readouterr().out)
    run = RunEntry(
        id="r",
        config="c",
        weather_year=2013,
        status="solved",
        solved=date(2026, 12, 1),
        **block,
    )
    assert run.files[0].sha256 == hashlib.sha256(b"abc").hexdigest()


def test_the_cli_fails_without_solved_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--root", str(tmp_path), "--run", "r"]) == 1
    assert "no results/r/networks/solved_*.nc" in capsys.readouterr().err
