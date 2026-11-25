"""The preflight script's pure comparators, on temp files only.

The script is loaded by path with `load_script`; names are read off that module.
Nothing here boots an instance or reads a real data dir.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from knowledge import Knowledge
from tests.support.scripts import load_script

REPO_ROOT = Path(__file__).resolve().parents[2]
preflight = load_script(REPO_ROOT / "scripts" / "preflight.py")
BLOCK = preflight.BLOCK
OK = preflight.OK
RUNNING_ROW = preflight.RUNNING_ROW
RUNNING_SCOPE = preflight.RUNNING_SCOPE
WARN = preflight.WARN
Z3_SNAKEMAKE_FLAG = preflight.Z3_SNAKEMAKE_FLAG
Check = preflight.Check
Ctx = preflight.Ctx
Instance = preflight.Instance
backends_default_status = preflight.backends_default_status
bundle_is_fresh = preflight.bundle_is_fresh
check_backends = preflight.check_backends
check_knowledge_anchor = preflight.check_knowledge_anchor
check_knowledge_tree = preflight.check_knowledge_tree
check_locks = preflight.check_locks
check_running = preflight.check_running
compare_revision = preflight.compare_revision
head_revision = preflight.head_revision
knowledge_root = preflight.knowledge_root
launch_entry = preflight.launch_entry
main = preflight.main
parse_ps = preflight.parse_ps
pin_trio = preflight.pin_trio
provider_state = preflight.provider_state
read_dotenv = preflight.read_dotenv
stamped_revision = preflight.stamped_revision

EUR = "29489d3b97bc7e5023aa02b96d3112e58258df7a"
EARTH = "8435f4c8cc05f30088933b37b7db497ff860dc53"
STALE = "9a0c6bc5a4c9d1f0b4c4d2e7a9b8c7d6e5f4a3b2"
PROFILE = (
    Path(__file__).resolve().parents[2]
    / "src/pypsa_app/backend/workflows/profiles/pypsa-eur.yaml"
)
FIXTURE_TREE = Path(__file__).resolve().parents[1] / "fixtures" / "knowledge"
FIXTURE_REF = "308c7397"
TOPIC = "topics/alpha"
CARRIER = "carriers/generation_conversion/hydro"
NOT_ANSWERING = "it is not answering /api/v1/version/: wait or restart"
RESTART = "restart it to pick up the current code"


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


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _repo(root: Path, *, pin: str = EUR, kb_sha: str | None = None) -> Path:
    """A superproject: the pypsa-eur profile at `pin`, the knowledge pin at `kb_sha`."""
    repo = root / "repo"
    profiles = repo / "src/pypsa_app/backend/workflows/profiles"
    profiles.mkdir(parents=True)
    text = PROFILE.read_text()
    current = next(line for line in text.splitlines() if line.startswith("pinned_ref:"))
    (profiles / "pypsa-eur.yaml").write_text(
        text.replace(current, f"pinned_ref: {pin}")
    )
    if kb_sha:
        (repo / "pins.toml").write_text(
            f'[[pin]]\npath = "src/pypsa_app/knowledge"\n'
            f'url = "https://example.org/kb.git"\nsha = "{kb_sha}"\n'
        )
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.org")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _knowledge(root: Path, **refs: str) -> Path:
    """The fixture tree with eur anchors at `EUR`, `refs` overriding per card."""
    kb = root / "kb"
    shutil.copytree(FIXTURE_TREE, kb)
    for path in kb.rglob("*.yaml"):
        path.write_text(path.read_text().replace(FIXTURE_REF, EUR))
    wind = kb / "carriers/generation_conversion/wind.yaml"
    head, _, tail = wind.read_text().rpartition(EUR)
    wind.write_text(head + EARTH + tail)
    for key, ref in refs.items():
        path = kb / f"{key}.yaml"
        path.write_text(path.read_text().replace(EUR, ref, 1))
    return kb


def _eur_cards(kb: Path) -> int:
    handle = Knowledge.open(kb, "pypsa-eur")
    assert handle is not None
    return len(handle.anchors())


def test_pin_trio_agrees_when_all_sources_match(tmp_path: Path) -> None:
    kb = _knowledge(tmp_path)

    trio = pin_trio(_repo(tmp_path), kb)

    assert trio.pinned_ref == EUR
    assert trio.agree
    assert trio.disagreeing == ()
    assert [s.name for s in trio.sources][1:] == sorted(
        s.name for s in trio.sources[1:]
    )
    assert f"{_eur_cards(kb)} cards at 29489d3b" in trio.describe()


def test_pin_trio_names_the_card_that_differs(tmp_path: Path) -> None:
    kb = _knowledge(tmp_path, **{CARRIER: STALE})

    trio = pin_trio(_repo(tmp_path), kb)

    assert [s.name for s in trio.disagreeing] == [CARRIER]
    assert f"9a0c6bc5  {CARRIER}" in trio.describe()
    assert f"{_eur_cards(kb) - 1} cards at 29489d3b" in trio.describe()


def test_pin_trio_names_a_method_card_that_differs(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path), _knowledge(tmp_path, **{"methods/flat": STALE}))

    assert [s.name for s in trio.disagreeing] == ["methods/flat"]


def test_pin_trio_ignores_earth_sections(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path), _knowledge(tmp_path))

    assert EARTH not in {s.sha for s in trio.sources}
    assert EARTH not in {s.sha for s in trio.disagreeing}


def test_pin_trio_without_a_tree_disagrees(tmp_path: Path) -> None:
    trio = pin_trio(_repo(tmp_path), tmp_path / "absent")

    assert not trio.agree
    assert [s.name for s in trio.disagreeing] == [trio.sources[-1].name]
    assert trio.sources[-1].name.startswith("knowledge cards")
    assert trio.sources[-1].sha is None


def test_pin_trio_disagrees_on_a_malformed_card(tmp_path: Path) -> None:
    kb = _knowledge(tmp_path)
    (kb / "topics/broken.yaml").write_text("models: [\n")

    trio = pin_trio(_repo(tmp_path), kb)

    assert not trio.agree
    assert next(s.name for s in trio.disagreeing).startswith("knowledge cards")
    assert trio.sources[-1].sha is None


def _kb_checkout(tmp_path: Path) -> tuple[Path, str]:
    """A git checkout of the knowledge fixture and its HEAD."""
    kb = _knowledge(tmp_path)
    _git(kb, "init", "-q", "-b", "main")
    _git(kb, "config", "user.email", "t@example.org")
    _git(kb, "config", "user.name", "t")
    _git(kb, "add", ".")
    _git(kb, "commit", "-q", "-m", "kb")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=kb, check=True, capture_output=True, text=True
    ).stdout.strip()
    _git(kb, "checkout", "-q", "--detach")
    return kb, head


def test_check_knowledge_tree_is_ok_at_the_pins_toml_sha(tmp_path: Path) -> None:
    kb, head = _kb_checkout(tmp_path)
    ctx = _ctx(tmp_path)
    ctx.repo, ctx.knowledge = _repo(tmp_path, kb_sha=head), kb

    check_knowledge_tree(ctx)

    row = next(c for c in ctx.checks if c.name == "knowledge tree")
    assert row.status == OK
    assert f"pin {head[:8]}" in row.actual


def test_check_knowledge_tree_warns_off_the_pins_toml_sha(tmp_path: Path) -> None:
    kb, _head = _kb_checkout(tmp_path)
    ctx = _ctx(tmp_path)
    ctx.repo, ctx.knowledge = _repo(tmp_path, kb_sha=STALE), kb

    check_knowledge_tree(ctx)

    row = next(c for c in ctx.checks if c.name == "knowledge tree")
    assert row.status == WARN
    assert f"pin {STALE[:8]}" in row.actual
    assert "bumping `sha` in pins.toml" in row.fix


def test_check_knowledge_tree_raises_on_a_malformed_pins_toml(tmp_path: Path) -> None:
    kb, _head = _kb_checkout(tmp_path)
    ctx = _ctx(tmp_path)
    ctx.repo, ctx.knowledge = _repo(tmp_path), kb
    (ctx.repo / "pins.toml").write_text("[[pin]\n")

    with pytest.raises(ValueError, match="array declaration"):
        check_knowledge_tree(ctx)


def _stale_ctx(tmp_path: Path, kb: Path) -> Ctx:
    ctx = _ctx(tmp_path)
    ctx.repo, ctx.knowledge = _repo(tmp_path), kb
    return ctx


def test_check_knowledge_anchor_caps_the_cards_it_names(tmp_path: Path) -> None:
    kb = _knowledge(tmp_path)
    alpha = (kb / "topics/alpha.yaml").read_text()
    for i in range(8):
        (kb / f"topics/stale-{i}.yaml").write_text(
            alpha.replace("id: alpha", f"id: stale-{i}").replace(EUR, STALE)
        )
    ctx = _stale_ctx(tmp_path, kb)

    check_knowledge_anchor(ctx)

    row = next(c for c in ctx.checks if c.name == "knowledge anchor")
    assert row.status == BLOCK
    assert row.actual.startswith("29489d3b  profile pinned_ref; ")
    assert row.actual.count("topics/stale-") == 6
    assert row.actual.endswith(f" …; {_eur_cards(kb) - 8} cards at 29489d3b")


def test_check_knowledge_anchor_is_ok_when_everything_matches(tmp_path: Path) -> None:
    ctx = _stale_ctx(tmp_path, _knowledge(tmp_path))

    check_knowledge_anchor(ctx)

    assert {c.name: c.status for c in ctx.checks} == {
        "knowledge anchor": OK,
        "stale anchors": OK,
    }


def test_the_one_anchor_row_warns_on_a_model_with_two_refs(tmp_path: Path) -> None:
    ctx = _stale_ctx(tmp_path, _knowledge(tmp_path, **{CARRIER: STALE}))

    check_knowledge_anchor(ctx)

    row = next(c for c in ctx.checks if c.name == "stale anchors")
    assert row.status == WARN
    assert "pypsa-eur" in row.actual
    assert "9a0c6bc5" in row.actual
    assert "29489d3b" in row.actual
    assert "pypsa-earth" not in row.actual


def test_parse_ps_reads_local_mode_instances() -> None:
    out = (
        "  101 Wed Oct  8 09:05:01 2026 /x/.venv/bin/python /x/.venv/bin/pypsa-app"
        " --port 8010 --data-dir /tmp/z3\n"
        "  102 Wed Oct  8 09:05:01 2026 node /x/pypsa-app.wt/vite --port 5173\n"
        "  103 Wed Oct  8 09:05:01 2026 uv run python scripts/preflight.py"
        " pypsa-app --port 1\n"
        "  104 Wed Oct  8 09:05:01 2026 pypsa-app --port $PORT\n"
        "  105 Wed Oct  8 09:05:01 2026 uv run pypsa-app --data-dir /d --port=8020\n"
        # No --port: dropped, since server-mode processes run without one too and
        # argv cannot tell the modes apart (local-mode-only scope, #485, #603).
        "  106 Wed Oct  8 09:05:01 2026 pypsa-app --data-dir /srv/server\n"
    )

    found = parse_ps(out)

    assert [(i.pid, i.port, i.data_dir) for i in found] == [
        (101, 8010, Path("/tmp/z3")),
        (104, None, None),
        (105, 8020, Path("/d")),
    ]
    assert time.localtime(found[0].started)[:6] == (2026, 10, 8, 9, 5, 1)


def _launch(tmp_path: Path, args: list[str], **extra: object) -> Path:
    launch = tmp_path / "launch.json"
    entry = {"name": "z3", "runtimeExecutable": "env", "runtimeArgs": args, **extra}
    launch.write_text(json.dumps({"configurations": [entry]}))
    return launch


def test_launch_entry_reads_equals_form_flags(tmp_path: Path) -> None:
    launch = _launch(
        tmp_path, ["uv", "run", "pypsa-app", "--port=8010", "--data-dir=/tmp/z3"]
    )

    assert launch_entry(launch, "z3") == (Path("/tmp/z3"), 8010, {})


def test_launch_entry_keeps_current_readings(tmp_path: Path) -> None:
    launch = _launch(
        tmp_path,
        ["A=1", "pypsa-app", "--data-dir", "/a", "--data-dir=/b", "--port", "1"],
        port=9000,
    )
    assert launch_entry(launch, "z3") == (Path("/a"), 9000, {"A": "1"})

    trailing = _launch(tmp_path, ["pypsa-app", "--port", "8010", "--data-dir"])
    assert launch_entry(trailing, "z3") == (None, 8010, {})

    with pytest.raises(ValueError, match="abc"):
        launch_entry(_launch(tmp_path, ["pypsa-app", "--port=abc"]), "z3")


def test_parse_ps_reads_equals_form_data_dir() -> None:
    out = (
        "  101 Wed Oct  8 09:05:01 2026 uv run pypsa-app --port=8010"
        " --data-dir=/tmp/z3\n"
        "  102 Wed Oct  8 09:05:01 2026 pypsa-app --port 8020 --data-dir /a"
        " --data-dir=/b --port 1\n"
        "  103 Wed Oct  8 09:05:01 2026 pypsa-app --port 8030 --data-dir\n"
        "  104 Wed Oct  8 09:05:01 2026 pypsa-app --data-dir /a --port\n"
    )

    assert [(i.pid, i.port, i.data_dir) for i in parse_ps(out)] == [
        (101, 8010, Path("/tmp/z3")),
        (102, 8020, Path("/a")),
        (103, 8030, None),
    ]


def _fake_fetch(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, str] | None
) -> list[str]:
    urls: list[str] = []

    def fake(url: str, timeout: float = 3.0) -> dict[str, str] | None:
        urls.append(url)
        return answer

    monkeypatch.setattr(preflight, "fetch_json", fake)
    return urls


def _running_row(ctx: Ctx) -> Check:
    (row,) = ctx.checks
    assert (row.group, row.name) == ("instance", RUNNING_ROW)
    assert row.expected.endswith(RUNNING_SCOPE)
    return row


@pytest.mark.parametrize("others", [[], [("other", 8020)]])
def test_check_running_is_ok_when_nothing_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, others: list[tuple[str, int]]
) -> None:
    urls = _fake_fetch(monkeypatch, {"agent": "ready"})
    instances = [Instance(7, port, tmp_path / d, time.time()) for d, port in others]
    ctx = _ctx(tmp_path)

    check_running(ctx, tmp_path / "mine", 8010, instances)

    row = _running_row(ctx)
    assert (row.status, row.actual, row.fix) == (OK, "none running", "")
    assert urls == []


def test_check_running_blocks_a_port_held_by_another_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls = _fake_fetch(monkeypatch, {"agent": "ready"})
    other = tmp_path / "other"
    ctx = _ctx(tmp_path)

    check_running(ctx, tmp_path / "mine", 8010, [Instance(7, 8010, other, 0.0)])

    row = _running_row(ctx)
    assert (row.status, row.actual, row.fix) == (
        BLOCK,
        f"pid 7 serves {other} on :8010",
        "stop it first (never put the port literal in one command with pkill -f)",
    )
    assert urls == []


@pytest.mark.parametrize(
    ("answer", "status", "agent", "fix"),
    [
        ({"agent": "ready"}, OK, "ready", ""),
        (None, WARN, "no answer", NOT_ANSWERING),
        (
            {"agent": "starting"},
            WARN,
            "starting",
            "the assistant is not ready: set the provider or wait for the subprocess",
        ),
    ],
)
def test_check_running_probes_this_data_dirs_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, str] | None,
    status: str,
    agent: str,
    fix: str,
) -> None:
    urls = _fake_fetch(monkeypatch, answer)
    mine = tmp_path / "mine"
    ctx = _ctx(tmp_path)

    check_running(ctx, mine, 8010, [Instance(7, 8010, mine, time.time())])

    row = _running_row(ctx)
    assert (row.status, row.actual, row.fix) == (
        status,
        f"pid 7 on :8010, agent {agent}",
        fix,
    )
    assert urls == ["http://127.0.0.1:8010/api/v1/version/"]


@pytest.mark.parametrize(
    ("answer", "agent", "fix"),
    [
        ({"agent": "ready"}, "ready", RESTART),
        (None, "no answer", f"{NOT_ANSWERING}; {RESTART}"),
    ],
)
def test_check_running_warns_on_an_instance_older_than_the_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, str] | None,
    agent: str,
    fix: str,
) -> None:
    _fake_fetch(monkeypatch, answer)
    now = time.time()
    source = tmp_path / "src" / "pkg" / "mod.py"
    source.parent.mkdir(parents=True)
    source.write_text("")
    os.utime(source, (now, now))
    mine = tmp_path / "mine"
    ctx = _ctx(tmp_path)

    check_running(ctx, mine, 8010, [Instance(7, 8010, mine, now - 3600)])

    row = _running_row(ctx)
    assert (row.status, row.actual, row.fix) == (
        WARN,
        f"pid 7 on :8010, agent {agent}, started before the newest change under src/",
        fix,
    )


def test_check_locks_is_ok_without_a_projects_dir(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    check_locks(ctx, tmp_path)

    assert [(c.group, c.name, c.status, c.actual, c.fix) for c in ctx.checks] == [
        ("instance", "snakemake locks", OK, "none", "")
    ]


def test_check_locks_is_ok_on_projects_without_locks(tmp_path: Path) -> None:
    (tmp_path / "projects" / "aaaaaaaa-1" / ".snakemake").mkdir(parents=True)
    ctx = _ctx(tmp_path)

    check_locks(ctx, tmp_path)

    assert [(c.group, c.name, c.status, c.actual, c.fix) for c in ctx.checks] == [
        ("instance", "snakemake locks", OK, "none", "")
    ]


def test_check_locks_names_each_locked_project_once(tmp_path: Path) -> None:
    for project, lock in [
        ("zzzzzzzz-2", "0.input.lock"),
        ("aaaaaaaa-1", "0.output.lock"),
        ("zzzzzzzz-2", "0.output.lock"),
    ]:
        locks = tmp_path / "projects" / project / ".snakemake" / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        (locks / lock).write_text("")
    ctx = _ctx(tmp_path)

    check_locks(ctx, tmp_path)

    assert [(c.group, c.name, c.status, c.actual, c.fix) for c in ctx.checks] == [
        (
            "instance",
            "snakemake locks",
            WARN,
            "3 in aaaaaaaa, zzzzzzzz",
            "a killed run left them; delete the lock files once nothing runs there",
        )
    ]


REPO_STUBS = (
    "check_fork",
    "check_knowledge_tree",
    "check_knowledge_anchor",
    "check_dependencies",
    "check_tree",
    "check_dotenv",
)
INSTANCE_ROWS = [
    "alembic revision",
    "provider",
    "backends.yaml",
    "snakemake locks",
    RUNNING_ROW,
]


def _stub_run_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instances: list[Instance]
) -> None:
    """Stub the context, ps and the tool-spawning repo checks; one row per check."""
    monkeypatch.setattr(preflight, "build_ctx", lambda *, ssh: (_ctx(tmp_path), {}))
    monkeypatch.setattr(preflight, "running_instances", lambda: instances)
    for name in REPO_STUBS:

        def stub(ctx: Ctx, *_: object, name: str = name) -> None:
            ctx.add("repo", name, OK, "", "")

        monkeypatch.setattr(preflight, name, stub)


def _run_args(tmp_path: Path, **kw: str | None) -> argparse.Namespace:
    return argparse.Namespace(
        ssh=False,
        data_dir=kw.get("data_dir"),
        launch=kw.get("launch"),
        from_data_dir=str(tmp_path / "from"),
    )


def test_run_has_no_instance_group_without_a_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_run_inputs(tmp_path, monkeypatch, [])

    checks = preflight.run(_run_args(tmp_path))

    assert [c.name for c in checks] == list(REPO_STUBS)
    assert all(c.group != "instance" for c in checks)


def test_run_adds_the_instance_group_after_the_repo_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _stub_run_inputs(tmp_path, monkeypatch, [])

    checks = preflight.run(_run_args(tmp_path, data_dir=str(data_dir)))

    assert [c.name for c in checks] == [*REPO_STUBS, *INSTANCE_ROWS]
    assert [c.group for c in checks[len(REPO_STUBS) :]] == ["instance"] * 5


def test_run_hands_the_launch_port_to_the_running_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    launch = _launch(
        tmp_path,
        ["uv", "run", "pypsa-app", "--data-dir", str(data_dir), "--port", "8010"],
    )
    monkeypatch.setattr(preflight, "LAUNCH_JSON", launch)
    other = Instance(7, 8010, tmp_path / "other", 0.0)
    _stub_run_inputs(tmp_path, monkeypatch, [other])

    checks = preflight.run(_run_args(tmp_path, launch="z3"))

    assert [c.name for c in checks] == [*REPO_STUBS, *INSTANCE_ROWS]
    assert checks[-1].status == BLOCK


@pytest.mark.parametrize(
    ("statuses", "code"),
    [([OK, WARN], 0), ([OK, BLOCK, WARN], 1)],
)
def test_main_json_prints_the_harness_rows_and_exits_on_block(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    statuses: list[str],
    code: int,
) -> None:
    checks = [
        Check("repo", f"row {i}", status, f"e{i}", f"a{i}", f"f{i}")
        for i, status in enumerate(statuses)
    ]
    monkeypatch.setattr(preflight, "run", lambda _args: checks)

    assert main(["--json"]) == code

    assert json.loads(capsys.readouterr().out) == [
        {
            "group": "repo",
            "name": f"row {i}",
            "status": status,
            "expected": f"e{i}",
            "actual": f"a{i}",
            "fix": f"f{i}",
        }
        for i, status in enumerate(statuses)
    ]
