"""Preflight for a usage test: every repo anchor and instance setting in one table.

Most wasted usage runs come from an anchor that drifted, not from the feature
under test: the knowledge anchor behind the fork pin, a database at an old
Alembic revision, a provider not re-set after a recreate, a leftover snakemake
lock, an instance already on the port, a stale vite bundle. This script
checks them all, read-only, and prints one table: group, check, status,
expected against actual, and the fix. It never writes a file, moves a
database, checks out a submodule or costs a model token; `--ssh` is the one
network probe.

Three groups: `repo` (the pins, the knowledge tree, the toy results, the
dependencies, the working tree), `instance` (the data dir a test will boot:
revision, provider, backends, the dataset store, snakemake locks, a running
process) and `sim`
(the scada harness environment). The instance group needs `--data-dir` or
`--launch <name>` (an entry of `.claude/launch.json`).

Run directly (the tests import its comparators, nothing else does):
    uv run python scripts/preflight.py                         # repo group only
    uv run python scripts/preflight.py --launch z3     # plus that entry's data dir
    uv run python scripts/preflight.py --data-dir ~/.local/share/pypsa-app-z3 \
        --sim --ssh --json

Exit 0 when nothing blocks, 1 otherwise. `warn` rows never fail the run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
FORK_REL = "workflows/pypsa-eur"
KNOWLEDGE_REL = "src/pypsa_app/knowledge"
VERSIONS_DIR = REPO / "src/pypsa_app/backend/alembic/versions"
STATIC_INDEX = REPO / "src/pypsa_app/backend/static/app/index.html"
FRONTEND_SRC = REPO / "frontend/app/src"
FRONTEND_LOCK = REPO / "frontend/app/package-lock.json"
LAUNCH_JSON = REPO / ".claude/launch.json"
USER_DATA_DIR = Path.home() / ".local/share/pypsa-app"
UPSTREAM_EUR = "https://github.com/PyPSA/pypsa-eur"
FORK_HTTPS = "https://github.com/lkslab/pypsa-eur"
# z3 runs only hit the http cache with this flag.
RUNNING_ROW = "running instance (local mode)"
RUNNING_SCOPE = (
    "; local-mode pypsa-app --port processes only,"
    " server-mode worker and exec-host are not covered"
)
Z3_SNAKEMAKE_FLAG = "--storage-cached-http-skip-remote-checks"
PROFILES_REL = "src/pypsa_app/backend/workflows/profiles"
# The trio reads only the cards the knowledge validator anchors.
EUR_CARD_GLOBS = ("topics/*.yaml", "carriers/*/*.yaml")
KNOWLEDGE_CARD_DIRS = ("topics", "carriers", "methods", "data_quality")
# Keys a `.env` still carries from before the workflow profiles.
DEAD_ENV_KEYS = ("DEFAULT_WORKFLOW_REPO",)
TOOL_TIMEOUT_S = 180

OK = "ok"
WARN = "warn"
BLOCK = "block"

_SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")
_ANCHOR_REF_RE = re.compile(r"\bref:\s*['\"]?([0-9a-f]{40})")
_EUR_ANCHOR_RE = re.compile(r'^EUR_ANCHOR\s*=\s*"([0-9a-f]{40})"', re.MULTILINE)
_EARTH_ANCHOR_RE = re.compile(r'"pypsa-earth":\s*"([0-9a-f]{40})"')
_REVISION_FILE_RE = re.compile(r"^(\d{4})_")


@dataclass
class Check:
    """One row of the table."""

    group: str
    name: str
    status: str
    expected: str
    actual: str
    fix: str = ""


@dataclass
class Instance:
    """A local-mode process found on this machine."""

    pid: int
    port: int | None
    data_dir: Path | None
    started: float


PROFILE_SOURCE = "profile pinned_ref"
GITLINK_SOURCE = f"gitlink {FORK_REL}"
EUR_ANCHOR_SOURCE = "knowledge EUR_ANCHOR"
NAMED_SOURCES = (PROFILE_SOURCE, GITLINK_SOURCE, EUR_ANCHOR_SOURCE)


@dataclass(frozen=True)
class PinSource:
    """One place that records a pypsa-eur commit, `sha` None when unreadable."""

    name: str
    sha: str | None


@dataclass(frozen=True)
class PinTrio:
    """Every recorded pypsa-eur commit, each held against the profile's pin."""

    pinned_ref: str | None
    sources: tuple[PinSource, ...]

    @property
    def disagreeing(self) -> tuple[PinSource, ...]:
        return tuple(
            s
            for s in self.sources
            if self.pinned_ref is None or s.sha != self.pinned_ref
        )

    @property
    def agree(self) -> bool:
        return not self.disagreeing

    def source(self, name: str) -> PinSource:
        return next(s for s in self.sources if s.name == name)

    def lines(self, max_cards: int | None = None) -> list[str]:
        """Named sources, disagreeing cards (capped), then the agreeing count."""
        out = [
            f"{short(s.sha)}  {s.name}" for s in self.sources if s.name in NAMED_SOURCES
        ]
        cards = [s for s in self.sources if s.name not in NAMED_SOURCES]
        disagreeing = set(self.disagreeing)
        off = [s for s in cards if s in disagreeing]
        shown = off if max_cards is None else off[:max_cards]
        out += [f"{short(s.sha)}  {s.name}" for s in shown]
        if len(shown) < len(off):
            out[-1] += " …"
        agreeing = len(cards) - len(off)
        if agreeing:
            out.append(f"{agreeing} cards at {short(self.pinned_ref)}")
        return out

    def describe(self) -> str:
        return "\n".join(self.lines())


@dataclass
class Ctx:
    """What several checks share."""

    repo: Path
    knowledge: Path
    pinned_ref: str | None
    head_revision: str | None
    installed_pypsa: str | None
    ssh: bool = False
    trio: PinTrio | None = None
    checks: list[Check] = field(default_factory=list)

    def add(
        self,
        group: str,
        name: str,
        status: str,
        expected: str,
        actual: str,
        fix: str = "",
    ) -> None:
        self.checks.append(Check(group, name, status, expected, actual, fix))


# --- small pure helpers (what the tests cover) -------------------------------


def git(args: list[str], cwd: Path, *, strip: bool = True) -> str | None:
    """`git <args>` in `cwd`, stdout (stripped unless told not to), None on failure."""
    try:
        proc = subprocess.run(  # noqa: S603 fixed argv
            ["git", *args],  # noqa: S607 git from PATH
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() if strip else proc.stdout


def gitlink(repo: Path, rel: str) -> str | None:
    """The commit the superproject records for the submodule at `rel`."""
    out = git(["ls-tree", "HEAD", rel], repo)
    if not out:
        return None
    parts = out.split()
    return parts[2] if len(parts) >= 3 and parts[1] == "commit" else None  # noqa: PLR2004


def short(sha: str | None) -> str:
    return sha[:8] if sha else "-"


def read_dotenv(path: Path) -> dict[str, str]:
    """`KEY=VALUE` lines of a dotenv file, quotes stripped, comments skipped."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip("'\"")
    return values


def knowledge_root(repo: Path, dotenv: dict[str, str], environ: dict[str, str]) -> Path:
    """The tree the app reads: `KNOWLEDGE_DIR` (env over .env), else the submodule."""
    raw = environ.get("KNOWLEDGE_DIR") or dotenv.get("KNOWLEDGE_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return repo / KNOWLEDGE_REL


def parse_eur_anchor(validate_py: str) -> str | None:
    m = _EUR_ANCHOR_RE.search(validate_py)
    return m.group(1) if m else None


def parse_earth_anchor(restructure_py: str) -> str | None:
    m = _EARTH_ANCHOR_RE.search(restructure_py)
    return m.group(1) if m else None


def scan_foreign_anchors(root: Path, known: set[str]) -> list[tuple[str, str]]:
    """Every `version_anchor` ref under the card dirs that is not a known anchor.

    The knowledge validator checks topics and carriers only, so a stale sha in
    `methods/` or `data_quality/` survives it.
    """
    found: list[tuple[str, str]] = []
    for sub in KNOWLEDGE_CARD_DIRS:
        base = root / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix not in {".yaml", ".yml", ".md"} or not path.is_file():
                continue
            rel = str(path.relative_to(root))
            shas = _ANCHOR_REF_RE.findall(path.read_text(errors="replace"))
            found.extend((rel, sha) for sha in shas if sha not in known)
    return found


def _eur_card_sources(knowledge: Path) -> list[PinSource]:
    """One source per `pypsa-eur` section of a topic or carrier card."""
    found: list[PinSource] = []
    paths = sorted(p for pattern in EUR_CARD_GLOBS for p in knowledge.glob(pattern))
    for path in paths:
        rel = str(path.relative_to(knowledge))
        try:
            card = yaml.safe_load(path.read_text())
        except (yaml.YAMLError, UnicodeDecodeError):
            found.append(PinSource(rel, None))
            continue
        models = card.get("models") if isinstance(card, dict) else None
        for entry in models if isinstance(models, list) else []:
            if not isinstance(entry, dict) or entry.get("model") != "pypsa-eur":
                continue
            anchor = entry.get("version_anchor")
            ref = anchor.get("ref") if isinstance(anchor, dict) else None
            found.append(PinSource(rel, str(ref) if ref else None))
    return found


def pin_trio(repo: Path, knowledge: Path) -> PinTrio:
    """Every pypsa-eur commit the repo and the knowledge tree record.

    The gitlink is read from the git tree, so the fork needs no checkout. A
    malformed profile raises `ValueError`.
    """
    # Imported here so `--help` and the tests of the other comparators stay cheap.
    from pypsa_app.backend.workflows.profile import load_profiles  # noqa: PLC0415

    profiles_dir = repo / PROFILES_REL
    profile = (
        load_profiles(profiles_dir).get("pypsa-eur") if profiles_dir.is_dir() else None
    )
    validate_py = knowledge / "tools/validate.py"
    sources = (
        PinSource(PROFILE_SOURCE, profile.pinned_ref if profile else None),
        PinSource(GITLINK_SOURCE, gitlink(repo, FORK_REL)),
        PinSource(
            EUR_ANCHOR_SOURCE,
            parse_eur_anchor(validate_py.read_text())
            if validate_py.is_file()
            else None,
        ),
        *_eur_card_sources(knowledge),
    )
    return PinTrio(profile.pinned_ref if profile else None, sources)


def scan_toy_versions(toymodels: Path, installed: str | None) -> list[tuple[str, str]]:
    """Toy models whose `results.yaml` came from another pypsa than `installed`."""
    stale: list[tuple[str, str]] = []
    if not toymodels.is_dir():
        return stale
    for results in sorted(toymodels.glob("*/results.yaml")):
        try:
            data = yaml.safe_load(results.read_text()) or {}
        except yaml.YAMLError:
            stale.append((results.parent.name, "unreadable"))
            continue
        version = str((data.get("meta") or {}).get("pypsa") or "missing")
        if version != installed:
            stale.append((results.parent.name, version))
    return stale


def head_revision(versions_dir: Path) -> str | None:
    """The newest revision id in the alembic versions dir (`0050_x.py` -> `0050`)."""
    ids = [
        m.group(1)
        for p in versions_dir.glob("*.py")
        if (m := _REVISION_FILE_RE.match(p.name))
    ]
    return max(ids) if ids else None


def open_ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True)


def stamped_revision(db: Path) -> str | None:
    """What `alembic_version` holds in a sqlite file, None when unreadable."""
    if not db.is_file():
        return None
    try:
        with open_ro(db) as con:
            row = con.execute("SELECT version_num FROM alembic_version").fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row else None


def compare_revision(stamped: str | None, head: str | None) -> str:
    if head is None:
        return WARN
    if stamped is None:
        return OK  # the first boot creates the database at head
    return OK if stamped == head else BLOCK


def provider_state(db: Path) -> tuple[set[str], int] | None:
    """(runtime_settings keys, number of default agent models); None if unreadable.

    A legacy data dir (before the `agent_models` table) reports its
    `user_settings` provider keys and no default; that is enough for the
    harness to copy from, not for an instance to run.
    """
    if not db.is_file():
        return None
    try:
        with open_ro(db) as con:
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            keys: set[str] = set()
            if "runtime_settings" in tables:
                keys |= {r[0] for r in con.execute("SELECT key FROM runtime_settings")}
            if "user_settings" in tables:
                keys |= {
                    r[0]
                    for r in con.execute(
                        "SELECT key FROM user_settings WHERE key LIKE 'agent_llm%'"
                    )
                }
            defaults = 0
            if "agent_models" in tables:
                defaults = int(
                    con.execute(
                        "SELECT count(*) FROM agent_models WHERE is_default"
                    ).fetchone()[0]
                )
    except sqlite3.Error:
        return None
    return keys, defaults


def backends_default_status(specs: list[Any]) -> tuple[str, str]:
    """How `access.default_backend` picks: one flagged, the only entry, or none."""
    if not specs:
        return OK, "no file, local only"
    flagged = [s.name for s in specs if getattr(s, "default", False)]
    if len(flagged) == 1:
        return OK, f"default: {flagged[0]}"
    if not flagged and len(specs) == 1:
        return OK, f"single entry: {specs[0].name}"
    if not flagged:
        return WARN, f"{len(specs)} entries, none default: runs land on local"
    return BLOCK, f"several defaults: {', '.join(flagged)}"


def bundle_is_fresh(index: Path, sources: list[Path]) -> tuple[bool, str]:
    """Whether the built frontend bundle is newer than every source behind it."""
    if not index.is_file():
        return False, "not built"
    built = index.stat().st_mtime
    newest = 0.0
    newest_path = ""
    for src in sources:
        candidates = (
            [src] if src.is_file() else list(src.rglob("*")) if src.is_dir() else []
        )
        for p in candidates:
            if p.is_file() and p.stat().st_mtime > newest:
                newest = p.stat().st_mtime
                newest_path = str(p.relative_to(REPO) if p.is_relative_to(REPO) else p)
    if newest > built:
        return False, f"older than {newest_path}"
    return True, "built after the newest source"


def launch_entry(
    launch_json: Path, name: str
) -> tuple[Path | None, int | None, dict[str, str]]:
    """(data dir, port, env assignments) of a `.claude/launch.json` entry."""
    data = json.loads(launch_json.read_text())
    for entry in data.get("configurations", []):
        if entry.get("name") != name:
            continue
        args: list[str] = list(entry.get("runtimeArgs", []))
        env = {
            k: v
            for k, _, v in (a.partition("=") for a in args if "=" in a and " " not in a)
        }
        data_dir = next(
            (
                Path(args[i + 1]).expanduser()
                for i, a in enumerate(args[:-1])
                if a == "--data-dir"
            ),
            None,
        )
        port = entry.get("port")
        if port is None:
            port = next(
                (int(args[i + 1]) for i, a in enumerate(args[:-1]) if a == "--port"),
                None,
            )
        return data_dir, port, env
    msg = f"no launch entry named {name!r} in {launch_json}"
    raise SystemExit(msg)


def parse_ps(out: str) -> list[Instance]:
    """Local-mode `pypsa-app` processes in `ps -eo pid=,lstart=,args=` output."""
    found: list[Instance] = []
    for line in out.splitlines():
        fields = line.split(maxsplit=6)
        if len(fields) < 7:  # noqa: PLR2004 pid, five lstart words, args
            continue
        pid_s, lstart, args = fields[0], " ".join(fields[1:6]), fields[6]
        parts = args.split()
        if not any(Path(p).name == "pypsa-app" for p in parts) or "preflight" in args:
            continue
        port_s = next(
            (
                a.removeprefix("--port=") if a != "--port" else parts[i + 1]
                for i, a in enumerate(parts)
                if (a == "--port" and i + 1 < len(parts)) or a.startswith("--port=")
            ),
            None,
        )
        if port_s is None:
            continue
        data_dir = next(
            (Path(parts[i + 1]) for i, a in enumerate(parts[:-1]) if a == "--data-dir"),
            None,
        )
        # `ps lstart` rather than `/proc/<pid>`, which macOS lacks.
        try:
            started = time.mktime(time.strptime(lstart, "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            started = 0.0
        port = int(port_s) if port_s.isdigit() else None
        found.append(Instance(int(pid_s), port, data_dir, started))
    return found


def running_instances() -> list[Instance]:
    """Local-mode `pypsa-app` processes on this machine, from `ps`."""
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid=,lstart=,args="],  # noqa: S607 ps from PATH
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_ps(out)


def fetch_json(url: str, timeout: float = 3.0) -> dict[str, Any] | None:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310 localhost only
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 localhost only
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def newest_mtime(paths: list[Path]) -> float:
    newest = 0.0
    for base in paths:
        for p in base.rglob("*.py") if base.is_dir() else [base]:
            if p.is_file():
                newest = max(newest, p.stat().st_mtime)
    return newest


# --- repo group --------------------------------------------------------------


def check_fork(ctx: Ctx) -> None:
    fork = ctx.repo / FORK_REL
    trio = ctx.trio or pin_trio(ctx.repo, ctx.knowledge)
    link = trio.source(GITLINK_SOURCE).sha
    pin = trio.pinned_ref
    ctx.add(
        "repo",
        "fork pin",
        OK if link and link == pin else BLOCK,
        f"gitlink {FORK_REL} == profiles/pypsa-eur.yaml pinned_ref",
        f"gitlink {short(link)}, pinned_ref {short(pin)}",
        ""
        if link and link == pin
        else "bump one of them: the gitlink and `pinned_ref` ship together",
    )
    head = git(["rev-parse", "HEAD"], fork)
    dirty = git(["status", "--porcelain"], fork)
    unpushed = git(["rev-list", "--count", "origin/dev..HEAD"], fork)
    pieces = [f"checkout {short(head)}"]
    status = OK
    fix = ""
    if head and link and head != link:
        status = WARN
        pieces.append(f"differs from gitlink {short(link)}")
        fix = (
            "a run clones the pin, so this only affects tests and the hub dry run; "
            "commit the gitlink move or leave it for the session that made it"
        )
    if dirty:
        status = WARN
        pieces.append(f"{len(dirty.splitlines())} dirty paths")
    if unpushed and unpushed != "0":
        status = WARN
        pieces.append(f"{unpushed} unpushed vs origin/dev")
        fix = (
            fix + "; " if fix else ""
        ) + "git -C workflows/pypsa-eur push origin HEAD:dev"
    ctx.add(
        "repo",
        "fork checkout",
        status,
        "checkout == gitlink, clean, pushed",
        ", ".join(pieces),
        fix,
    )


def check_knowledge_tree(ctx: Ctx) -> None:
    link = gitlink(ctx.repo, KNOWLEDGE_REL)
    root = ctx.knowledge
    bundled = root == (ctx.repo / KNOWLEDGE_REL)
    head = git(["rev-parse", "HEAD"], root)
    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    where = "the submodule" if bundled else f"KNOWLEDGE_DIR {root}"
    pieces = [f"{where} at {short(head)} ({branch})", f"gitlink {short(link)}"]
    status = OK
    fix = ""
    if head and link and head != link:
        status = WARN
        behind = git(["rev-list", "--count", f"{link}..HEAD"], root)
        pieces.append(f"{behind or '?'} commits ahead of the gitlink")
        fix = (
            f"the app reads {where}; ship it with "
            f"`git -C {KNOWLEDGE_REL} checkout {short(head)}` + commit the gitlink"
        )
    dirty = git(["status", "--porcelain"], root)
    if dirty:
        status = WARN
        pieces.append(f"{len(dirty.splitlines())} dirty paths")
    if branch and branch != "HEAD":
        unpushed = git(["rev-list", "--count", f"origin/{branch}..HEAD"], root)
        if unpushed and unpushed != "0":
            status = WARN
            pieces.append(f"{unpushed} unpushed vs origin/{branch}")
            fix = (fix + "; " if fix else "") + f"git -C {root} push origin {branch}"
        bot_behind = git(["rev-list", "--count", "origin/dev..HEAD"], root)
        if bot_behind and bot_behind != "0":
            pieces.append(f"bot origin/dev {bot_behind} behind")
    ctx.add(
        "repo",
        "knowledge tree",
        status,
        "gitlink == the tree the app reads, clean, pushed",
        ", ".join(pieces),
        fix,
    )


def check_knowledge_anchor(ctx: Ctx) -> None:
    trio = ctx.trio or pin_trio(ctx.repo, ctx.knowledge)
    restructure = ctx.knowledge / "archive/tools/restructure.py"
    earth = (
        parse_earth_anchor(restructure.read_text()) if restructure.is_file() else None
    )
    pin = trio.pinned_ref
    off = [
        s for s in trio.disagreeing if s.name not in (PROFILE_SOURCE, GITLINK_SOURCE)
    ]
    ctx.add(
        "repo",
        "knowledge anchor",
        OK if not off else BLOCK,
        "EUR_ANCHOR in tools/validate.py and every eur topic and carrier card"
        " == pinned_ref (the referee's check_anchor compares cards with the checkout)",
        "; ".join(trio.lines(max_cards=6)),
        ""
        if not off
        else "re-anchor the knowledge tree on the pin (its CLAUDE.md recipe: fetch by"
        " URL, EUR_ANCHOR, sed refs+dates, validate, resolve), or pin the app to"
        " the anchor",
    )
    known = {s for s in (pin, earth) if s}
    foreign = scan_foreign_anchors(ctx.knowledge, known)
    ctx.add(
        "repo",
        "stale anchors",
        OK if not foreign else WARN,
        "every version_anchor ref is the eur or earth anchor"
        " (the validator skips methods/ and data_quality/)",
        "none"
        if not foreign
        else ", ".join(f"{p} {short(s)}" for p, s in foreign[:6])
        + (" …" if len(foreign) > 6 else ""),  # noqa: PLR2004
        ""
        if not foreign
        else "re-anchor those cards by hand; the sed recipe misses them",
    )


def run_tool(ctx: Ctx, script: str) -> tuple[int | None, str]:
    path = ctx.knowledge / "tools" / script
    if not path.is_file():
        return None, "missing"
    try:
        proc = subprocess.run(  # noqa: S603 fixed argv
            [sys.executable, "-B", str(path)],
            cwd=ctx.knowledge,
            capture_output=True,
            text=True,
            check=False,
            timeout=TOOL_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"did not run: {e}"
    tail = (proc.stdout.strip() or proc.stderr.strip()).splitlines()
    return proc.returncode, tail[-1] if tail else ""


def check_knowledge_tools(ctx: Ctx) -> None:
    for script in ("validate.py", "resolve_eur_citations.py"):
        code, last = run_tool(ctx, script)
        ctx.add(
            "repo",
            f"knowledge tools/{script}",
            OK if code == 0 else BLOCK,
            "exit 0",
            f"exit {code}: {last}" if code is not None else last,
            "" if code == 0 else f"cd {ctx.knowledge} && python3 -B tools/{script}",
        )


def check_toy_results(ctx: Ctx) -> None:
    stale = scan_toy_versions(ctx.knowledge / "toymodels", ctx.installed_pypsa)
    ctx.add(
        "repo",
        "toy results",
        OK if not stale else WARN,
        f"every results.yaml meta.pypsa == installed {ctx.installed_pypsa}",
        "all current" if not stale else ", ".join(f"{slug} ({v})" for slug, v in stale),
        ""
        if not stale
        else "uv run python "
        + str(ctx.knowledge / "toymodels/_lib/run.py")
        + " "
        + " ".join(s for s, _ in stale),
    )


def check_dependencies(ctx: Ctx) -> None:
    try:
        proc = subprocess.run(
            ["uv", "sync", "--check", "--extra", "dev", "--extra", "server"],  # noqa: S607 uv from PATH
            cwd=ctx.repo,
            capture_output=True,
            text=True,
            check=False,
            timeout=TOOL_TIMEOUT_S,
        )
        code: int | None = proc.returncode
        detail = (proc.stderr.strip().splitlines() or [""])[-1]
    except (OSError, subprocess.SubprocessError) as e:
        code, detail = None, str(e)
    ctx.add(
        "repo",
        "python env",
        OK if code == 0 else BLOCK,
        "uv sync --check passes",
        "in sync" if code == 0 else detail,
        "" if code == 0 else "uv sync --extra dev --extra server",
    )
    fresh, why = bundle_is_fresh(STATIC_INDEX, [FRONTEND_SRC, FRONTEND_LOCK])
    ctx.add(
        "repo",
        "frontend bundle",
        OK if fresh else BLOCK,
        "static/app/index.html newer than frontend/app/src and package-lock.json",
        why,
        "" if fresh else "cd frontend/app && npm install && npx vite build",
    )


def check_tree(ctx: Ctx) -> None:
    status_out = (
        git(
            ["status", "--porcelain", "--ignore-submodules=dirty"],
            ctx.repo,
            strip=False,
        )
        or ""
    )
    tracked = [line for line in status_out.splitlines() if not line.startswith("??")]
    untracked_src = [
        line[3:] for line in status_out.splitlines() if line.startswith("?? src/")
    ]
    pieces = []
    if tracked:
        pieces.append(
            f"{len(tracked)} modified: " + ", ".join(line[3:] for line in tracked[:4])
        )
    if untracked_src:
        pieces.append("untracked under src/: " + ", ".join(untracked_src[:4]))
    ctx.add(
        "repo",
        "working tree",
        OK if not pieces else WARN,
        "clean; nothing another session is mid-way through",
        "clean" if not pieces else "; ".join(pieces),
        ""
        if not pieces
        else "a test runs whatever is in the tree: know whose work this is first",
    )


def check_dotenv(ctx: Ctx, dotenv: dict[str, str]) -> None:
    dead = [k for k in DEAD_ENV_KEYS if k in dotenv]
    keys = ", ".join(sorted(dotenv)) or "none"
    ctx.add(
        "repo",
        ".env",
        OK if not dead else WARN,
        "only live keys",
        f"sets {keys}",
        ""
        if not dead
        else f"delete {', '.join(dead)} from .env (dead since the workflow profiles)",
    )


# --- instance group ----------------------------------------------------------


def check_revision(ctx: Ctx, data_dir: Path) -> None:
    db = data_dir / "pypsa-app.db"
    stamped = stamped_revision(db)
    status = compare_revision(stamped, ctx.head_revision)
    if status == BLOCK:
        fix = (
            "the user's own instance: recreating loses its projects, their call"
            if data_dir.resolve() == USER_DATA_DIR.resolve()
            else f"mv {db} {db}.bak-{stamped}"
            " (the next boot creates a fresh one; re-set the provider after)"
        )
    else:
        fix = ""
    ctx.add(
        "instance",
        "alembic revision",
        status,
        f"stamped == head {ctx.head_revision}",
        f"stamped {stamped or 'no database yet'}",
        fix,
    )


def check_provider(ctx: Ctx, data_dir: Path, from_data_dir: Path) -> None:
    state = provider_state(data_dir / "pypsa-app.db")
    if state is None:
        ctx.add(
            "instance",
            "provider",
            WARN,
            "base url, key and a default model in the database",
            "no database yet",
            f"after the first boot: copy from {from_data_dir}"
            " (PUT /api/v1/settings/agent-llm, PATCH /api/v1/settings/agent-models)",
        )
        return
    keys, defaults = state
    has_url = "agent_llm_base_url" in keys
    has_key = "agent_llm_api_key" in keys
    ok = has_url and has_key and defaults == 1
    ctx.add(
        "instance",
        "provider",
        OK if ok else BLOCK,
        "agent_llm_base_url + agent_llm_api_key set, one default agent model",
        f"url {'set' if has_url else 'unset'}, key {'set' if has_key else 'unset'},"
        f" {defaults} default model(s)",
        ""
        if ok
        else "with the instance up: PUT /api/v1/settings/agent-llm then"
        f" PATCH /api/v1/settings/agent-models (values from {from_data_dir})",
    )


def check_datasets(ctx: Ctx, data_dir: Path) -> None:
    """The dataset store the input maps read: every kept dataset at the
    version the pinned fork asks for, read from the fork submodule, nothing
    fetched or written."""
    fix = f"uv run python scripts/sync_datasets.py --data-dir {data_dir} --fetch"
    try:
        proc = subprocess.run(  # noqa: S603 fixed argv
            [
                sys.executable,
                "-B",
                str(REPO / "scripts" / "sync_datasets.py"),
                "--data-dir",
                str(data_dir),
                "--from-checkout",
                str(REPO / FORK_REL),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=TOOL_TIMEOUT_S,
        )
        rows = json.loads(proc.stdout)["rows"] if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        rows = None
    if rows is None:
        ctx.add("instance", "datasets", WARN, "store readable", "unreadable", fix)
        return
    for row in rows:
        present = row["status"] == "present"
        ctx.add(
            "instance",
            f"dataset {row['dataset']}",
            OK if present else WARN,
            f"{row.get('version') or 'a version'} in the store",
            row["status"],
            "" if present else fix,
        )


def check_backends(ctx: Ctx, data_dir: Path) -> None:
    from pypsa_app.backend.services.runs.backends_file import (  # noqa: PLC0415 heavy import, only with a data dir
        BackendsFileError,
        load_backends_file,
    )

    path = data_dir / "backends.yaml"
    try:
        specs = load_backends_file(path)
    except BackendsFileError as e:
        ctx.add(
            "instance", "backends.yaml", BLOCK, "loads", str(e.detail), f"fix {path}"
        )
        return
    status, actual = backends_default_status(specs)
    ctx.add(
        "instance",
        "backends.yaml",
        status,
        "one default backend",
        actual,
        "" if status == OK else f"set `default: true` on one entry in {path}",
    )
    for spec in specs:
        missing = (
            [Z3_SNAKEMAKE_FLAG] if Z3_SNAKEMAKE_FLAG not in spec.snakemake_args else []
        )
        ctx.add(
            "instance",
            f"backend {spec.name}",
            OK if not missing else WARN,
            "carries the sweep settings",
            "complete" if not missing else "missing " + ", ".join(missing),
            "" if not missing else f"add them to the {spec.name} entry in {path}",
        )
        if ctx.ssh:
            target = f"{spec.user}@{spec.host}" if spec.user else spec.host
            try:
                proc = subprocess.run(  # noqa: S603 fixed argv
                    [  # noqa: S607 ssh from PATH
                        "ssh",
                        "-o",
                        "BatchMode=yes",
                        "-o",
                        "ConnectTimeout=10",
                        target,
                        "true",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
                reachable, detail = (
                    proc.returncode == 0,
                    (proc.stderr.strip().splitlines() or ["ok"])[-1],
                )
            except (OSError, subprocess.SubprocessError) as e:
                reachable, detail = False, str(e)
            ctx.add(
                "instance",
                f"ssh {spec.host}",
                OK if reachable else BLOCK,
                "key-based login works",
                "reachable" if reachable else detail,
                "" if reachable else "VPN, agent or key: `ssh " + target + "` by hand",
            )


def check_locks(ctx: Ctx, data_dir: Path) -> None:
    locks = (
        sorted((data_dir / "projects").glob("*/.snakemake/locks/*"))
        if (data_dir / "projects").is_dir()
        else []
    )
    ctx.add(
        "instance",
        "snakemake locks",
        OK if not locks else WARN,
        "no leftover locks in project workdirs",
        "none"
        if not locks
        else f"{len(locks)} in "
        + ", ".join(sorted({p.parents[2].name[:8] for p in locks})),
        ""
        if not locks
        else "a killed run left them; delete the lock files once nothing runs there",
    )


# pixi's own installer puts the binary here; a desktop launcher's PATH often
# lacks it, and the dry run then dies with a bare errno (lkslab/pypsa-app#506).
HOME_PIXI = Path.home() / ".pixi" / "bin" / "pixi"
PIXI_ENV_MARKER = Path(".pixi") / "envs" / "default" / "bin" / "snakemake"


def pixi_setting(dotenv: dict[str, str], environ: dict[str, str]) -> str:
    """The `pixi_path` setting as the instance will read it: env, then `.env`."""
    return environ.get("PIXI_PATH") or dotenv.get("PIXI_PATH") or "pixi"


def executable_on(name: str, path_value: str) -> str | None:
    """Where `name` resolves on the PATH string `path_value`, or None.

    A name with a directory part is itself, when executable: the setting
    bypasses PATH then, as the app does."""
    if os.sep in name:
        return name if os.access(name, os.X_OK) else None
    for entry in path_value.split(os.pathsep):
        candidate = Path(entry) / name if entry else None
        if candidate and candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def process_path(pid: int) -> str | None:
    """The PATH a running process was started with, from /proc; None where
    that is unreadable (macOS, or a process of another user)."""
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    for entry in raw.split(b"\0"):
        if entry.startswith(b"PATH="):
            return entry[len(b"PATH=") :].decode(errors="replace")
    return None


def pixi_env_installed(project_dir: Path) -> bool:
    """Has `pixi install` run in this checkout (the dry run's first call
    otherwise installs the whole environment, minutes and gigabytes)."""
    return (project_dir / PIXI_ENV_MARKER).is_file()


def check_pixi(
    ctx: Ctx,
    data_dir: Path,
    instances: list[Instance],
    launch_env: dict[str, str],
    pixi_path: str,
    environ: dict[str, str],
) -> None:
    fix_path = (
        f"start it with {HOME_PIXI.parent} on PATH (a PATH=... entry in launch.json)"
    )
    found = executable_on(pixi_path, environ.get("PATH", ""))
    if found is None and os.sep not in pixi_path and os.access(HOME_PIXI, os.X_OK):
        found = str(HOME_PIXI)
    ctx.add(
        "instance",
        "pixi binary",
        OK if found else BLOCK,
        f"{pixi_path!r} on PATH or at {HOME_PIXI}",
        found or "not found",
        "" if found else "install pixi (pixi.sh) or set PIXI_PATH to its full path",
    )

    mine = [
        i
        for i in instances
        if i.data_dir and i.data_dir.resolve() == data_dir.resolve()
    ]
    if mine:
        pid = mine[0].pid
        path = process_path(pid)
        on_path = executable_on(pixi_path, path) if path is not None else None
        if path is None:
            status, actual, fix = WARN, f"pid {pid}: PATH unreadable", ""
        elif on_path:
            status, actual, fix = OK, f"pid {pid}: {on_path}", ""
        else:
            status, fix = BLOCK, fix_path
            actual = f"pid {pid}: not on its PATH ({path})"
    elif "PATH" in launch_env:
        on_launch = executable_on(pixi_path, launch_env["PATH"])
        status = OK if on_launch else BLOCK
        actual = f"launch entry: {on_launch or 'not on its PATH'}"
        fix = "" if on_launch else fix_path
    else:
        status = WARN
        actual = "none running; the launch entry sets no PATH"
        fix = fix_path
    ctx.add(
        "instance",
        "pixi on the instance's PATH",
        status,
        f"{pixi_path!r} resolves from the PATH the app process spawns with",
        actual,
        fix,
    )

    projects = sorted(p.parent for p in (data_dir / "projects").glob("*/pixi.lock"))
    missing = [p for p in projects if not pixi_env_installed(p)]
    ctx.add(
        "instance",
        "project pixi envs",
        WARN if missing else OK,
        "every project checkout with a pixi.lock has .pixi/envs/default installed",
        f"{len(projects) - len(missing)} of {len(projects)} installed"
        if projects
        else "no project checkouts",
        ""
        if not missing
        else "first dry run installs it (minutes, gigabytes, inside the 900 s "
        f"dry-run timeout); pre-install: cd {missing[0]} && pixi install --locked"
        + (f" (and {len(missing) - 1} more)" if len(missing) > 1 else ""),
    )


def check_running(
    ctx: Ctx, data_dir: Path, port: int | None, instances: list[Instance]
) -> None:
    mine = [
        i
        for i in instances
        if i.data_dir and i.data_dir.resolve() == data_dir.resolve()
    ]
    on_port = [i for i in instances if port is not None and i.port == port]
    if not mine and not on_port:
        ctx.add(
            "instance",
            RUNNING_ROW,
            OK,
            "none, or this data dir's" + RUNNING_SCOPE,
            "none running",
            "",
        )
        return
    if on_port and not mine:
        other = on_port[0]
        ctx.add(
            "instance",
            RUNNING_ROW,
            BLOCK,
            f"port {port} free or serving {data_dir}" + RUNNING_SCOPE,
            f"pid {other.pid} serves {other.data_dir} on :{port}",
            "stop it first (never put the port literal in one command with pkill -f)",
        )
        return
    inst = mine[0]
    version = (
        fetch_json(f"http://127.0.0.1:{inst.port}/api/v1/version/")
        if inst.port
        else None
    )
    agent = (version or {}).get("agent", "no answer")
    stale_code = inst.started < newest_mtime([ctx.repo / "src"])
    status = OK
    pieces = [f"pid {inst.pid} on :{inst.port}", f"agent {agent}"]
    fix = ""
    if version is None:
        status = WARN
        fix = "it is not answering /api/v1/version/: wait or restart"
    elif agent != "ready":
        status = WARN
        fix = "the assistant is not ready: set the provider or wait for the subprocess"
    if stale_code:
        status = WARN
        pieces.append("started before the newest change under src/")
        fix = (fix + "; " if fix else "") + "restart it to pick up the current code"
    ctx.add(
        "instance",
        RUNNING_ROW,
        status,
        "answers, agent ready, started after the last code change" + RUNNING_SCOPE,
        ", ".join(pieces),
        fix,
    )


# --- sim group ---------------------------------------------------------------


def check_sim(ctx: Ctx, environ: dict[str, str]) -> None:
    url = environ.get("SCADA_WORKFLOW_URL")
    ctx.add(
        "sim",
        "SCADA_WORKFLOW_URL",
        OK if url and url.rstrip("/") != UPSTREAM_EUR else BLOCK,
        "the fork (`pypsa-eur` model id or its URL), never upstream",
        url or "unset (defaults to upstream PyPSA/pypsa-eur: no cache on z3)",
        ""
        if url and url.rstrip("/") != UPSTREAM_EUR
        else "export SCADA_WORKFLOW_URL=pypsa-eur",
    )
    ref = environ.get("SCADA_WORKFLOW_REF")
    ctx.add(
        "sim",
        "SCADA_WORKFLOW_REF",
        OK
        if not ref or ref == ctx.pinned_ref or (ctx.pinned_ref or "").startswith(ref)
        else WARN,
        "unset (the pin) or the pin itself",
        ref or "unset",
        ""
        if not ref
        else "unset it unless the batch is meant to run another fork commit",
    )
    sim_keys = ("SCADA_SIM_BASE_URL", "SCADA_SIM_MODEL", "SCADA_SIM_API_KEY")
    missing = [k for k in sim_keys if not environ.get(k)]
    ctx.add(
        "sim",
        "simulated user model",
        OK if not missing else BLOCK,
        "SCADA_SIM_BASE_URL, _MODEL and _API_KEY set",
        "set" if not missing else "missing " + ", ".join(missing),
        ""
        if not missing
        else "export SCADA_SIM_BASE_URL=http://127.0.0.1:8787/v1"
        " SCADA_SIM_MODEL=gpt-5.6-sol SCADA_SIM_API_KEY=codex-proxy",
    )
    assistant_keys = (
        "SCADA_ASSISTANT_BASE_URL",
        "SCADA_ASSISTANT_API_KEY",
        "SCADA_ASSISTANT_MODELS",
    )
    if all(environ.get(k) for k in assistant_keys):
        ctx.add(
            "sim",
            "assistant provider",
            OK,
            "from env or a data dir",
            "SCADA_ASSISTANT_* set",
        )
    else:
        source = Path(
            environ.get("SCADA_ASSISTANT_FROM_DATA_DIR") or USER_DATA_DIR
        ).expanduser()
        state = provider_state(source / "pypsa-app.db")
        has = bool(state and {"agent_llm_base_url", "agent_llm_api_key"} <= state[0])
        ctx.add(
            "sim",
            "assistant provider",
            OK if has else BLOCK,
            "SCADA_ASSISTANT_* or a provider in SCADA_ASSISTANT_FROM_DATA_DIR",
            f"copied from {source}" if has else f"nothing to copy in {source}",
            ""
            if has
            else "export SCADA_ASSISTANT_FROM_DATA_DIR=~/.local/share/pypsa-app-z3"
            " (or the SCADA_ASSISTANT_* trio)",
        )
    rewrite = (
        git(["config", "--global", "--get-regexp", r"url\..*insteadof"], ctx.repo) or ""
    )
    ok = FORK_HTTPS in rewrite or bool(environ.get("GIT_CONFIG_GLOBAL"))
    ctx.add(
        "sim",
        "fork clone auth",
        OK if ok else WARN,
        f"a git insteadOf rewrite for {FORK_HTTPS} (or GIT_CONFIG_GLOBAL)",
        "present"
        if ok
        else "absent: the harness's https clone of the private fork would prompt",
        ""
        if ok
        else "git config --global url.git@github.com:lkslab/pypsa-eur.git.insteadOf"
        f" {FORK_HTTPS}",
    )
    ctx.add(
        "sim",
        "budget",
        OK,
        "pass --budget-eur on the batch",
        "reminder: 4.3 ct per core-hour on z3",
    )


# --- wiring ------------------------------------------------------------------


def build_ctx(*, ssh: bool) -> tuple[Ctx, dict[str, str]]:
    dotenv = read_dotenv(REPO / ".env")
    knowledge = knowledge_root(REPO, dotenv, dict(os.environ))
    trio = pin_trio(REPO, knowledge)
    try:
        installed: str | None = metadata.version("pypsa")
    except metadata.PackageNotFoundError:
        installed = None
    ctx = Ctx(
        repo=REPO,
        knowledge=knowledge,
        pinned_ref=trio.pinned_ref,
        head_revision=head_revision(VERSIONS_DIR),
        installed_pypsa=installed,
        ssh=ssh,
        trio=trio,
    )
    return ctx, dotenv


def run(args: argparse.Namespace) -> list[Check]:
    ctx, dotenv = build_ctx(ssh=args.ssh)
    check_fork(ctx)
    check_knowledge_tree(ctx)
    check_knowledge_anchor(ctx)
    check_knowledge_tools(ctx)
    check_toy_results(ctx)
    check_dependencies(ctx)
    check_tree(ctx)
    check_dotenv(ctx, dotenv)
    data_dir: Path | None = Path(args.data_dir).expanduser() if args.data_dir else None
    port: int | None = None
    launch_env: dict[str, str] = {}
    if args.launch:
        data_dir, port, launch_env = launch_entry(LAUNCH_JSON, args.launch)
    if data_dir is not None:
        instances = running_instances()
        environ = dict(os.environ)
        check_revision(ctx, data_dir)
        check_provider(ctx, data_dir, Path(args.from_data_dir).expanduser())
        check_backends(ctx, data_dir)
        check_datasets(ctx, data_dir)
        check_locks(ctx, data_dir)
        check_pixi(
            ctx, data_dir, instances, launch_env, pixi_setting(dotenv, environ), environ
        )
        check_running(ctx, data_dir, port, instances)
    if args.sim:
        check_sim(ctx, dict(os.environ))
    return ctx.checks


def emit(line: str = "") -> None:
    print(line)  # noqa: T201 the script's one output channel


def render(checks: list[Check]) -> None:
    group = ""
    for c in checks:
        if c.group != group:
            group = c.group
            emit(f"\n[{group}]")
        emit(f"  {c.status.upper():5} {c.name}: {c.actual}")
        if c.status != OK:
            emit(f"        expected: {c.expected}")
            if c.fix:
                emit(f"        fix: {c.fix}")
    blocks = [c.name for c in checks if c.status == BLOCK]
    warns = sum(1 for c in checks if c.status == WARN)
    emit()
    if blocks:
        emit(
            f"blocked by: {', '.join(blocks)}"
            + (f" ({warns} warnings)" if warns else "")
        )
    else:
        emit("ready" + (f" with {warns} warnings" if warns else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--data-dir", help="the data dir the test instance boots on")
    target.add_argument(
        "--launch", help="a .claude/launch.json entry name (z3, z3-hotspot, ...)"
    )
    parser.add_argument(
        "--from-data-dir",
        default=str(Path.home() / ".local/share/pypsa-app-z3"),
        help="where a provider can be copied from after a recreate",
    )
    parser.add_argument(
        "--ssh", action="store_true", help="probe each slurm-ssh backend's host"
    )
    parser.add_argument(
        "--sim", action="store_true", help="also check the scada harness environment"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the rows as JSON instead of the table",
    )
    args = parser.parse_args(argv)
    checks = run(args)
    if args.json:
        emit(json.dumps([asdict(c) for c in checks], indent=2))
    else:
        render(checks)
    return 1 if any(c.status == BLOCK for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
