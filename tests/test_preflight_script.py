"""The preflight script's pure comparators, on temp files only.

Functions are imported straight from scripts.preflight, the same way
tests/test_architecture_docs.py imports scripts.generate_architecture_docs.
Nothing here boots an instance or reads a real data dir.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from scripts.preflight import (
    BLOCK,
    EUR_ANCHOR_SOURCE,
    GITLINK_SOURCE,
    OK,
    WARN,
    Z3_SNAKEMAKE_FLAG,
    Check,
    Ctx,
    backends_default_status,
    bundle_is_fresh,
    check_backends,
    check_knowledge_anchor,
    check_pixi,
    check_sim,
    compare_revision,
    executable_on,
    head_revision,
    knowledge_root,
    launch_entry,
    parse_earth_anchor,
    parse_eur_anchor,
    parse_ps,
    pin_trio,
    pixi_env_installed,
    pixi_setting,
    process_path,
    provider_state,
    read_dotenv,
    scan_foreign_anchors,
    scan_toy_versions,
    stamped_revision,
)

EUR = "29489d3b97bc7e5023aa02b96d3112e58258df7a"
EARTH = "8435f4c8cc05f30088933b37b7db497ff860dc53"
STALE = "9a0c6bc5a4c9d1f0b4c4d2e7a9b8c7d6e5f4a3b2"
PROFILE = (
    Path(__file__).resolve().parents[1]
    / "src/pypsa_app/backend/workflows/profiles/pypsa-eur.yaml"
)
TOPIC = "topics/e-fuels.yaml"
CARRIER = "carriers/generation_conversion/electrolysers.yaml"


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


def _fake_binary(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_executable_on_walks_the_path_string(tmp_path: Path) -> None:
    binary = _fake_binary(tmp_path / "bin" / "pixi")
    (tmp_path / "empty").mkdir()
    path_value = os.pathsep.join([str(tmp_path / "empty"), "", str(tmp_path / "bin")])

    assert executable_on("pixi", path_value) == str(binary)
    assert executable_on("pixi", str(tmp_path / "empty")) is None
    # A full path is the setting bypassing PATH, as the app does.
    assert executable_on(str(binary), "") == str(binary)
    assert executable_on(str(tmp_path / "absent"), "") is None


def test_pixi_setting_prefers_the_environment() -> None:
    assert pixi_setting({}, {}) == "pixi"
    assert pixi_setting({"PIXI_PATH": "/opt/pixi"}, {}) == "/opt/pixi"
    both = pixi_setting({"PIXI_PATH": "/opt/pixi"}, {"PIXI_PATH": "/env/pixi"})
    assert both == "/env/pixi"


@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="/proc only")
def test_process_path_reads_a_live_process() -> None:
    assert process_path(os.getpid()) == os.environ.get("PATH")
    assert process_path(2**22 + 12345) is None


def test_pixi_env_installed_looks_for_snakemake(tmp_path: Path) -> None:
    assert not pixi_env_installed(tmp_path)
    _fake_binary(tmp_path / ".pixi" / "envs" / "default" / "bin" / "snakemake")
    assert pixi_env_installed(tmp_path)


def test_check_pixi_rows(tmp_path: Path) -> None:
    binary = _fake_binary(tmp_path / "bin" / "pixi")
    installed = tmp_path / "projects" / "a"
    (installed / ".pixi").mkdir(parents=True)
    (installed / "pixi.lock").write_text("")
    _fake_binary(installed / ".pixi" / "envs" / "default" / "bin" / "snakemake")
    bare = tmp_path / "projects" / "b"
    bare.mkdir()
    (bare / "pixi.lock").write_text("")
    environ = {"PATH": str(tmp_path / "bin")}

    ctx = _ctx(tmp_path)
    check_pixi(ctx, tmp_path, [], {"PATH": "/nowhere"}, "pixi", environ)
    rows = {c.name: c for c in ctx.checks}
    assert (rows["pixi binary"].status, rows["pixi binary"].actual) == (OK, str(binary))
    assert rows["pixi on the instance's PATH"].status == BLOCK
    assert rows["project pixi envs"].status == WARN
    assert rows["project pixi envs"].actual == "1 of 2 installed"
    assert str(bare) in rows["project pixi envs"].fix

    ctx = _ctx(tmp_path)
    check_pixi(ctx, tmp_path, [], {"PATH": str(tmp_path / "bin")}, "pixi", environ)
    rows = {c.name: c for c in ctx.checks}
    assert rows["pixi on the instance's PATH"].status == OK

    ctx = _ctx(tmp_path)
    check_pixi(ctx, tmp_path, [], {}, "pixi", {"PATH": "/nowhere"})
    rows = {c.name: c for c in ctx.checks}
    assert rows["pixi binary"].status in (OK, BLOCK)  # the real ~/.pixi decides
    assert rows["pixi on the instance's PATH"].status == WARN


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


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _repo(root: Path, *, pin: str = EUR, link: str = EUR) -> Path:
    """A superproject: the pypsa-eur profile at `pin`, the fork gitlink at `link`."""
    repo = root / "repo"
    profiles = repo / "src/pypsa_app/backend/workflows/profiles"
    profiles.mkdir(parents=True)
    text = PROFILE.read_text()
    current = next(line for line in text.splitlines() if line.startswith("pinned_ref:"))
    (profiles / "pypsa-eur.yaml").write_text(
        text.replace(current, f"pinned_ref: {pin}")
    )
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.org")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", ".")
    _git(
        repo,
        "update-index",
        "--add",
        "--cacheinfo",
        f"160000,{link},workflows/pypsa-eur",
    )
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _card(eur: str) -> str:
    return (
        "id: x\nmodels:\n"
        f"- model: pypsa-eur\n  version_anchor:\n    ref: {eur}\n"
        f"- model: pypsa-earth\n  version_anchor:\n    ref: {EARTH}\n"
    )


def _knowledge(
    root: Path, *, anchor: str = EUR, topic: str = EUR, carrier: str = EUR
) -> Path:
    kb = root / "kb"
    (kb / "tools").mkdir(parents=True)
    (kb / "tools/validate.py").write_text(f'EUR_ANCHOR = "{anchor}"\n')
    for rel, sha in [(TOPIC, topic), (CARRIER, carrier)]:
        (kb / rel).parent.mkdir(parents=True, exist_ok=True)
        (kb / rel).write_text(_card(sha))
    return kb


def test_pin_trio_agrees_when_all_sources_match(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path), _knowledge(tmp_path))

    assert trio.pinned_ref == EUR
    assert trio.agree
    assert trio.disagreeing == ()
    assert [s.name for s in trio.sources][-2:] == [CARRIER, TOPIC]
    assert "2 cards at 29489d3b" in trio.describe()


def test_pin_trio_names_the_card_that_differs(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path), _knowledge(tmp_path, carrier=STALE))

    assert [s.name for s in trio.disagreeing] == [CARRIER]
    assert f"9a0c6bc5  {CARRIER}" in trio.describe()
    assert "1 cards at 29489d3b" in trio.describe()


def test_pin_trio_flags_a_differing_eur_anchor(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path), _knowledge(tmp_path, anchor=STALE))

    assert [s.name for s in trio.disagreeing] == [EUR_ANCHOR_SOURCE]


def test_pin_trio_flags_a_differing_gitlink(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path, link=STALE), _knowledge(tmp_path))

    assert [s.name for s in trio.disagreeing] == [GITLINK_SOURCE]
    assert trio.source(GITLINK_SOURCE).sha == STALE


def test_pin_trio_ignores_earth_sections(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path), _knowledge(tmp_path))

    assert EARTH not in {s.sha for s in trio.sources}
    assert EARTH not in {s.sha for s in trio.disagreeing}


def test_pin_trio_without_the_validator_disagrees(tmp_path: Path) -> None:
    kb = _knowledge(tmp_path)
    shutil.rmtree(kb / "tools")

    trio = pin_trio(_repo(tmp_path), kb)

    assert not trio.agree
    assert trio.source(EUR_ANCHOR_SOURCE).sha is None
    assert [s.name for s in trio.disagreeing] == [EUR_ANCHOR_SOURCE]


def test_check_knowledge_anchor_caps_the_cards_it_names(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    kb = _knowledge(tmp_path)
    for i in range(8):
        (kb / f"topics/stale-{i}.yaml").write_text(_card(STALE))
    (kb / "topics/broken.yaml").write_text("models: [\n")
    ctx = _ctx(tmp_path)
    ctx.repo, ctx.knowledge = repo, kb

    check_knowledge_anchor(ctx)

    row = next(c for c in ctx.checks if c.name == "knowledge anchor")
    assert row.status == BLOCK
    assert row.actual.startswith(
        f"29489d3b  profile pinned_ref; 29489d3b  {GITLINK_SOURCE}"
    )
    assert "-  topics/broken.yaml" in row.actual
    assert row.actual.count("topics/stale-") == 5
    assert row.actual.endswith(" …; 2 cards at 29489d3b")


def test_parse_ps_reads_local_mode_instances() -> None:
    out = (
        "  101 Wed Oct  8 09:05:01 2026 /x/.venv/bin/python /x/.venv/bin/pypsa-app"
        " --port 8010 --data-dir /tmp/z3\n"
        "  102 Wed Oct  8 09:05:01 2026 node /x/pypsa-app.wt/vite --port 5173\n"
        "  103 Wed Oct  8 09:05:01 2026 uv run python scripts/preflight.py"
        " pypsa-app --port 1\n"
        "  104 Wed Oct  8 09:05:01 2026 pypsa-app --port $PORT\n"
        "  105 Wed Oct  8 09:05:01 2026 uv run pypsa-app --data-dir /d --port=8020\n"
    )

    found = parse_ps(out)

    assert [(i.pid, i.port, i.data_dir) for i in found] == [
        (101, 8010, Path("/tmp/z3")),
        (104, None, None),
        (105, 8020, Path("/d")),
    ]
    assert time.localtime(found[0].started)[:6] == (2026, 10, 8, 9, 5, 1)


_SIM_ENV = {
    "SCADA_WORKFLOW_URL": "pypsa-eur",
    "SCADA_SIM_BASE_URL": "http://127.0.0.1:8787/v1",
    "SCADA_SIM_MODEL": "m",
    "SCADA_SIM_API_KEY": "k",
    "SCADA_ASSISTANT_BASE_URL": "u",
    "SCADA_ASSISTANT_API_KEY": "k",
    "SCADA_ASSISTANT_MODELS": "m",
    "GIT_CONFIG_GLOBAL": "/tmp/gitconfig",
}


def test_check_sim_ready_environment_has_no_blocks(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    check_sim(ctx, _SIM_ENV)
    assert {c.group for c in ctx.checks} == {"sim"}
    assert not [c for c in ctx.checks if c.status == BLOCK]


def test_check_sim_blocks_upstream_workflow_and_missing_user_model(
    tmp_path: Path,
) -> None:
    ctx = _ctx(tmp_path)
    env = {
        **_SIM_ENV,
        "SCADA_WORKFLOW_URL": "https://github.com/PyPSA/pypsa-eur/",
    }
    del env["SCADA_SIM_API_KEY"]
    check_sim(ctx, env)
    blocked = {c.name for c in ctx.checks if c.status == BLOCK}
    assert blocked == {"SCADA_WORKFLOW_URL", "simulated user model"}


def test_check_sim_warns_on_foreign_workflow_ref(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.pinned_ref = "abc123"
    check_sim(ctx, {**_SIM_ENV, "SCADA_WORKFLOW_REF": "def456"})
    row = next(c for c in ctx.checks if c.name == "SCADA_WORKFLOW_REF")
    assert row.status == WARN
