"""The preflight script's pure comparators, on temp files only.

Functions are imported straight from scripts.preflight, the same way
tests/test_architecture_docs.py imports scripts.generate_architecture_docs.
Nothing here boots an instance or reads a real data dir.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from scripts.preflight import (
    BLOCK,
    OK,
    WARN,
    Z3_SNAKEMAKE_FLAG,
    Check,
    Ctx,
    backends_default_status,
    bundle_is_fresh,
    check_backends,
    compare_revision,
    head_revision,
    knowledge_root,
    launch_entry,
    main,
    parse_earth_anchor,
    parse_eur_anchor,
    provider_state,
    read_dotenv,
    scan_foreign_anchors,
    scan_toy_versions,
    stamped_revision,
)

EUR = "29489d3b97bc7e5023aa02b96d3112e58258df7a"
EARTH = "8435f4c8cc05f30088933b37b7db497ff860dc53"
STALE = "9a0c6bc5a4c9d1f0b4c4d2e7a9b8c7d6e5f4a3b2"


def test_head_revision_is_the_newest_id(tmp_path: Path) -> None:
    (tmp_path / "0049_initial_schema.py").write_text("")
    (tmp_path / "0050_initial_schema.py").write_text("")
    (tmp_path / "__init__.py").write_text("")

    assert head_revision(tmp_path) == "0050"
    assert head_revision(tmp_path / "absent") is None


def test_stamped_revision_reads_sqlite_and_tolerates_absence(tmp_path: Path) -> None:
    db = tmp_path / "pypsa-app.db"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE alembic_version (version_num TEXT)")
        con.execute("INSERT INTO alembic_version VALUES ('0040')")

    assert stamped_revision(db) == "0040"
    assert stamped_revision(tmp_path / "missing.db") is None


@pytest.mark.parametrize(
    ("stamped", "head", "status"),
    [
        ("0050", "0050", OK),
        ("0040", "0050", BLOCK),
        (None, "0050", OK),
        ("0050", None, WARN),
    ],
)
def test_compare_revision(stamped: str | None, head: str | None, status: str) -> None:
    assert compare_revision(stamped, head) == status


def test_provider_state_unions_runtime_and_legacy_user_settings(tmp_path: Path) -> None:
    db = tmp_path / "pypsa-app.db"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE runtime_settings (key TEXT, value TEXT)")
        con.execute("INSERT INTO runtime_settings VALUES ('agent_llm_api_key', 'k')")
        con.execute("CREATE TABLE user_settings (user_id TEXT, key TEXT, value TEXT)")
        con.execute(
            "INSERT INTO user_settings VALUES ('u', 'agent_llm_base_url', 'http://x')"
        )
        con.execute("CREATE TABLE agent_models (id TEXT, is_default INTEGER)")
        con.execute("INSERT INTO agent_models VALUES ('m1', 1), ('m2', 0)")

    state = provider_state(db)

    assert state is not None
    keys, defaults = state
    assert {"agent_llm_api_key", "agent_llm_base_url"} <= keys
    assert defaults == 1
    assert provider_state(tmp_path / "missing.db") is None


def test_scan_toy_versions_names_the_stale_models(tmp_path: Path) -> None:
    for slug, version in [("a", "0.35.1"), ("b", "1.3.0")]:
        model = tmp_path / slug
        model.mkdir()
        (model / "results.yaml").write_text(
            f"numbers: {{}}\nmeta:\n  pypsa: '{version}'\n"
        )
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "results.yaml").write_text("numbers: {}\n")

    assert scan_toy_versions(tmp_path, "0.35.1") == [("b", "1.3.0"), ("c", "missing")]
    assert scan_toy_versions(tmp_path / "absent", "0.35.1") == []


def test_scan_foreign_anchors_finds_the_sha_the_validator_skips(tmp_path: Path) -> None:
    topics = tmp_path / "topics"
    topics.mkdir()
    (topics / "x.md").write_text(f"version_anchor: {{ref: {EUR}, date: 2026-10-10}}\n")
    methods = tmp_path / "methods" / "annual-matching"
    methods.mkdir(parents=True)
    (methods / "spec.yaml").write_text(f"version_anchor:\n  ref: '{STALE}'\n")

    found = scan_foreign_anchors(tmp_path, {EUR, EARTH})

    assert found == [("methods/annual-matching/spec.yaml", STALE)]


def test_anchor_parsers() -> None:
    assert parse_eur_anchor(f'# comment\nEUR_ANCHOR = "{EUR}"\n') == EUR
    assert parse_eur_anchor("EUR_ANCHOR = None\n") is None
    assert parse_earth_anchor(f'ANCHORS = {{"pypsa-earth": "{EARTH}"}}') == EARTH


def test_backends_default_status() -> None:
    class Spec:
        def __init__(self, name: str, *, default: bool = False) -> None:
            self.name = name
            self.default = default

    assert backends_default_status([]) == (OK, "no file, local only")
    assert backends_default_status([Spec("z3")])[0] == OK
    assert backends_default_status([Spec("z3", default=True), Spec("x")])[0] == OK
    assert backends_default_status([Spec("z3"), Spec("x")])[0] == WARN
    assert (
        backends_default_status([Spec("z3", default=True), Spec("x", default=True)])[0]
        == BLOCK
    )


def test_bundle_is_fresh_compares_mtimes(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    source = src / "a.ts"
    source.write_text("")
    index = tmp_path / "index.html"
    index.write_text("")
    now = time.time()
    os.utime(source, (now - 100, now - 100))
    os.utime(index, (now, now))

    assert bundle_is_fresh(index, [src])[0] is True

    os.utime(source, (now + 100, now + 100))

    assert bundle_is_fresh(index, [src])[0] is False
    assert bundle_is_fresh(tmp_path / "missing.html", [src]) == (False, "not built")


def test_launch_entry_reads_data_dir_port_and_env(tmp_path: Path) -> None:
    launch = tmp_path / "launch.json"
    launch.write_text(
        json.dumps(
            {
                "configurations": [
                    {
                        "name": "z3",
                        "runtimeExecutable": "env",
                        "runtimeArgs": [
                            "RUN_CONCURRENCY=3",
                            "uv",
                            "run",
                            "pypsa-app",
                            "--port",
                            "8010",
                            "--data-dir",
                            "/tmp/x",
                        ],
                        "port": 8010,
                    }
                ]
            }
        )
    )

    data_dir, port, env = launch_entry(launch, "z3")

    assert data_dir == Path("/tmp/x")
    assert port == 8010
    assert env == {"RUN_CONCURRENCY": "3"}
    with pytest.raises(SystemExit):
        launch_entry(launch, "nope")


def test_dotenv_and_knowledge_root(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# c\nKNOWLEDGE_DIR='/kb'\nDEAD=1\n\nbroken line\n")

    values = read_dotenv(env_file)

    assert values == {"KNOWLEDGE_DIR": "/kb", "DEAD": "1"}
    assert knowledge_root(tmp_path, values, {}) == Path("/kb")
    assert knowledge_root(tmp_path, values, {"KNOWLEDGE_DIR": "/env"}) == Path("/env")
    assert knowledge_root(tmp_path, {}, {}) == tmp_path / "src/pypsa_app/knowledge"


def _ctx(tmp_path: Path) -> Ctx:
    return Ctx(
        repo=tmp_path,
        knowledge=tmp_path,
        pinned_ref=None,
        head_revision=None,
        installed_pypsa=None,
    )


@pytest.mark.parametrize(
    ("args", "status", "actual"),
    [
        (["--rerun-incomplete"], WARN, f"missing {Z3_SNAKEMAKE_FLAG}"),
        (["--rerun-incomplete", Z3_SNAKEMAKE_FLAG], OK, "complete"),
    ],
)
def test_check_backends_on_a_slurm_ssh_spec_without_config(
    tmp_path: Path, args: list[str], status: str, actual: str
) -> None:
    flags = "".join(f"\n      - '{a}'" for a in args)
    (tmp_path / "backends.yaml").write_text(
        "backends:\n"
        "  - name: z3\n"
        "    type: slurm-ssh\n"
        "    host: login.example.org\n"
        f"    snakemake_args:{flags}\n"
    )
    ctx = _ctx(tmp_path)

    check_backends(ctx, tmp_path)

    rows = {c.name: c for c in ctx.checks}
    assert set(rows) == {"backends.yaml", "backend z3"}
    assert rows["backends.yaml"].status == OK
    assert (rows["backend z3"].status, rows["backend z3"].actual) == (status, actual)


def test_the_sim_group_is_gone() -> None:
    with pytest.raises(SystemExit):
        main(["--sim"])


def test_a_check_serialises_with_the_harness_keys() -> None:
    check = Check("repo", "fork pin", OK, "a", "b")

    rows = json.loads(json.dumps([asdict(check)]))

    assert rows == [
        {
            "group": "repo",
            "name": "fork pin",
            "status": OK,
            "expected": "a",
            "actual": "b",
            "fix": "",
        }
    ]
