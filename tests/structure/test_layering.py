"""Structural layering rules the `[tool.importlinter]` contract syntax cannot
express, pinned so they cannot drift back.

Import-direction rules (which layer may import which, which packages a
module may never reach into) now live in `[tool.importlinter]` in
`pyproject.toml`, enforced by the `lint-imports` pre-commit hook. Only rules
that need something finer than an import edge stay here: a bare-name/attr
scan for a setting that must be confined to specific files, or a route
module's own import-allowlist.

Every rule reads source through `tests/structure/walker.py`, so a rule is
checked without importing the module under test.
"""

from __future__ import annotations

import ast
import re
import shutil
import sys
from typing import TYPE_CHECKING

from tests.structure.walker import (
    REPO_ROOT,
    SRC_ROOT,
    imports_of,
    names_and_attrs_of,
    parse,
    py_files,
)

if TYPE_CHECKING:
    from pathlib import Path

PYPSA_APP_ROOT = SRC_ROOT / "pypsa_app"
BACKEND_ROOT = SRC_ROOT / "pypsa_app" / "backend"
RUNNER_ROOT = SRC_ROOT / "runner"


def _matches(modules: set[str], *prefixes: str) -> set[str]:
    """The subset of `modules` that is one of `prefixes` or a submodule of one."""
    return {
        m for m in modules if any(m == p or m.startswith(f"{p}.") for p in prefixes)
    }


_ROUTES_ROOT = "pypsa_app.backend.api.routes"


def test_routes_never_import_other_route_modules() -> None:
    """A route delegates to a service or a shared `api/` helper, never to
    another route module. `__init__.py` aggregators, which wire sub-routers
    into one `router`, are the one sanctioned exception.
    """
    offenders = {}
    for path in py_files(BACKEND_ROOT / "api" / "routes"):
        if path.name == "__init__.py":
            continue
        route_imports = _matches(imports_of(path), _ROUTES_ROOT)
        if route_imports:
            offenders[str(path.relative_to(BACKEND_ROOT))] = route_imports
    assert not offenders, offenders


# The workdir path is resolved exactly once, in workdir/paths.py. Everywhere
# else derives it from a value that module already handed back (a Project's
# resolved dir, an HpcRunSpec's workdir, a ProjectDirInfo's workdir), never
# from these raw settings again.
_WORKDIR_ROOT_NAMES = frozenset({"projects_path", "projects_root", "workdir_root"})
_WORKDIR_ROOT_ALLOWED_FILES = frozenset(
    {
        "pypsa_app/backend/settings.py",
        "pypsa_app/backend/workdir/paths.py",
        "runner/exechost/settings.py",
        "runner/exechost/app.py",
    }
)


_LAYOUT_LITERALS = (".pypsa-app", ".record", "project.json", "manifest.json")
_APP_DIR_IMPORT = "runner.control.APP_DIR"
_APP_DIR_IMPORT_ALLOWED = "pypsa_app/backend/services/runs/compute/"
_LAYOUT_LITERAL_ALLOWED_FILES: frozenset[str] = frozenset()


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """The `id()` of every docstring constant node in `tree`."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def _layout_literals(path: Path) -> set[str]:
    """The non-docstring string constants in `path` that contain a layout name."""
    tree = parse(path)
    docstrings = _docstring_nodes(tree)
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and any(name in node.value for name in _LAYOUT_LITERALS)
    }


def _imports_app_dir(path: Path) -> bool:
    """Whether `path` imports `APP_DIR` or reads it as any module's attribute."""
    if _APP_DIR_IMPORT in imports_of(path):
        return True
    return any(
        isinstance(node, ast.Attribute) and node.attr == "APP_DIR"
        for node in ast.walk(parse(path))
    )


def app_layout_offenders(root: Path) -> dict[str, set[str]]:
    """Every module under `root` outside `backend/workdir/` that names the layout."""
    found: dict[str, set[str]] = {}
    for path in py_files(root):
        rel = f"{root.name}/{path.relative_to(root).as_posix()}"
        if rel.startswith(f"{root.name}/backend/workdir/"):
            continue
        hits: set[str] = set()
        if not rel.startswith(_APP_DIR_IMPORT_ALLOWED) and _imports_app_dir(path):
            hits.add("APP_DIR")
        if rel not in _LAYOUT_LITERAL_ALLOWED_FILES:
            hits |= _layout_literals(path)
        if hits:
            found[rel] = hits
    return found


def test_app_layout_is_named_only_by_workdir() -> None:
    """Outside `backend/workdir/`, nothing imports `APP_DIR` (bar compute backends) or
    spells a layout name in a string."""
    assert not app_layout_offenders(PYPSA_APP_ROOT)


def test_app_layout_scanner_reports_planted_violations(tmp_path: Path) -> None:
    root = tmp_path / "pypsa_app"
    (root / "backend" / "services").mkdir(parents=True)
    (root / "backend" / "services" / "a.py").write_text(
        "from runner.control import APP_DIR\n"
    )
    (root / "backend" / "services" / "b.py").write_text('X = "x/.pypsa-app/y"\n')
    (root / "backend" / "services" / "c.py").write_text(
        '"""Mentions .pypsa-app/ and project.json."""\n\n'
        'def f() -> None:\n    """Also .record here."""\n'
    )
    (root / "backend" / "services" / "d.py").write_text(
        "from runner import control\nX = control.APP_DIR\n"
    )
    (root / "backend" / "services" / "g.py").write_text(
        "import runner.control as rc\nX = rc.APP_DIR\n"
    )
    (root / "backend" / "workdir").mkdir()
    (root / "backend" / "workdir" / "e.py").write_text('X = ".record"\n')
    compute = root / "backend" / "services" / "runs" / "compute"
    compute.mkdir(parents=True)
    (compute / "f.py").write_text("from runner.control import APP_DIR\n")
    assert app_layout_offenders(root) == {
        "pypsa_app/backend/services/a.py": {"APP_DIR"},
        "pypsa_app/backend/services/b.py": {"x/.pypsa-app/y"},
        "pypsa_app/backend/services/d.py": {"APP_DIR"},
        "pypsa_app/backend/services/g.py": {"APP_DIR"},
    }


_RUNS_PATH_NAME = frozenset({"runs_path"})
_RUNS_PATH_ALLOWED_FILES = frozenset(
    {
        "pypsa_app/backend/settings.py",
        "pypsa_app/backend/services/runs/storage.py",
    }
)


def test_runs_path_is_confined_to_settings_and_run_storage() -> None:
    """`runs_path` never appears outside the two modules allowed to read it:
    `runs/storage.py` is the only reader, every caller goes through a run id
    instead (`run_dir`, `console_log_path`, ...)."""
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for path in py_files(PYPSA_APP_ROOT)
        if str(path.relative_to(SRC_ROOT)) not in _RUNS_PATH_ALLOWED_FILES
        for hits in [names_and_attrs_of(path) & _RUNS_PATH_NAME]
        if hits
    }
    assert not offenders, offenders


def test_workdir_root_names_are_confined_to_settings_and_projects_workdir() -> None:
    """`projects_path`/`projects_root`/`workdir_root` never appear outside the
    two modules allowed to read them, across the whole backend, the agent
    service, and runner.
    """
    packages = (
        SRC_ROOT / "pypsa_app",
        SRC_ROOT / "runner",
    )
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for package in packages
        for path in py_files(package)
        if str(path.relative_to(SRC_ROOT)) not in _WORKDIR_ROOT_ALLOWED_FILES
        for hits in [names_and_attrs_of(path) & _WORKDIR_ROOT_NAMES]
        if hits
    }
    assert not offenders, offenders


_MONITOR_WRITER_ALLOWED_FILES = frozenset(
    {
        "pypsa_app/backend/services/agent/monitors.py",
        "pypsa_app/backend/services/agent/resume.py",
    }
)
_MONITOR_STATE_ATTRS = frozenset(
    {
        "state",
        "outcome",
        "settled_at",
        "early_fired_at",
        "delivered_message_id",
        "early_delivered_message_id",
    }
)


def _monitor_write_calls(path: Path) -> set[str]:
    """The `ast.Call` sites in `path` that construct or write an `AgentMonitor`,
    either `AgentMonitor(...)` or `update`, `delete` or `insert` called with
    the bare name `AgentMonitor` as first positional argument. A
    `select(AgentMonitor)` read never matches.
    """
    hits: set[str] = set()
    for node in ast.walk(parse(path)):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id == "AgentMonitor":
            hits.add("AgentMonitor(...)")
        elif (
            node.func.id in ("update", "delete", "insert")
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "AgentMonitor"
        ):
            hits.add(f"{node.func.id}(AgentMonitor)")
    return hits


def _monitor_attr_writes(tree: ast.Module) -> set[str]:
    """The attribute assignments to a monitor state column in a module naming
    `AgentMonitor` or `MonitorState`, where a write bypasses the update calls above."""
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.name for node in ast.walk(tree) if isinstance(node, ast.alias)
    }
    if not names & {"AgentMonitor", "MonitorState"}:
        return set()
    hits: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign):
            targets = [node.target]
        else:
            continue
        hits.update(
            f".{target.attr} = ..."
            for target in targets
            if isinstance(target, ast.Attribute) and target.attr in _MONITOR_STATE_ATTRS
        )
    return hits


def test_monitor_attr_write_guard_flags_a_write_and_ignores_other_modules() -> None:
    offender = (
        "from m import MonitorState\n\n"
        "def f(row):\n    row.state = MonitorState.FIRED\n"
    )
    bystander = "def f(row):\n    row.state = 1\n"
    counted = "from m import AgentMonitor\n\ndef f(row):\n    row.outcome |= {}\n"
    assert _monitor_attr_writes(ast.parse(offender)) == {".state = ..."}
    assert _monitor_attr_writes(ast.parse(bystander)) == set()
    assert _monitor_attr_writes(ast.parse(counted)) == {".outcome = ..."}


def test_monitor_rows_are_written_only_by_monitors_and_resume() -> None:
    """`services/agent/monitors.py` and `resume.py` (the delivery stamps) are the only
    modules allowed to construct or write an `AgentMonitor` row, by call or by
    attribute write. A `select(AgentMonitor)` read stays allowed everywhere.
    """
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for path in py_files(PYPSA_APP_ROOT)
        if str(path.relative_to(SRC_ROOT)) not in _MONITOR_WRITER_ALLOWED_FILES
        for hits in [_monitor_write_calls(path) | _monitor_attr_writes(parse(path))]
        if hits
    }
    assert not offenders, offenders


_TURN_OPENER_ALLOWED_FILES = frozenset(
    {
        "pypsa_app/backend/services/agent/turn_open.py",
        "pypsa_app/backend/services/agent/resume.py",
    }
)


def _agent_message_constructor_calls(path: Path) -> set[str]:
    """Every `ast.Call` in `path` that is `AgentMessage(...)`."""
    hits: set[str] = set()
    for node in ast.walk(parse(path)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "AgentMessage"
        ):
            hits.add("AgentMessage(...)")
    return hits


def test_agent_messages_are_created_only_by_turn_openers() -> None:
    """`AgentMessage(...)` is constructed only where a turn is opened, in
    `turn_open.py` (the shared core, and a posted turn's own prompt row)
    and `resume.py` (a resume turn's event row). A new construction site
    anywhere else, or one that regresses back to `session.py` now that
    `open_interactive_turn` moved out of it, is caught here instead of
    drifting back silently.
    """
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for path in py_files(PYPSA_APP_ROOT)
        if str(path.relative_to(SRC_ROOT)) not in _TURN_OPENER_ALLOWED_FILES
        for hits in [_agent_message_constructor_calls(path)]
        if hits
    }
    assert not offenders, offenders


def test_models_is_a_leaf() -> None:
    """The table modules import nothing from pypsa_app outside the models package."""
    offenders = {
        path.name: outside
        for path in py_files(BACKEND_ROOT / "models")
        if (
            outside := {
                module
                for module in imports_of(path)
                if module.split(".")[0] == "pypsa_app"
                and module != "pypsa_app.backend.models"
                and not module.startswith("pypsa_app.backend.models.")
            }
        )
    }
    assert not offenders, offenders


_PLUGIN_DIR = RUNNER_ROOT / "plugin" / "snakemake_logger_plugin_pypsa_app"


def _non_standalone_imports(package_dir: Path) -> dict[str, set[str]]:
    allowed_top_level = set(sys.stdlib_module_names) | {
        "snakemake_interface_logger_plugins"
    }
    return {
        path.name: offenders
        for path in sorted(package_dir.glob("*.py"))
        for offenders in [
            {
                module
                for module in imports_of(path, include_relative=False)
                if module.split(".")[0] not in allowed_top_level
            }
        ]
        if offenders
    }


def test_plugin_package_is_standalone(tmp_path: Path) -> None:
    """Plugin files import only the stdlib, the logger interface and each other."""
    assert list(_PLUGIN_DIR.glob("*.py"))
    assert not _non_standalone_imports(_PLUGIN_DIR)

    planted = tmp_path / "plugin"
    shutil.copytree(_PLUGIN_DIR, planted)
    with (planted / "events.py").open("a") as f:
        f.write("\nimport pydantic\n")
    assert _non_standalone_imports(planted) == {"events.py": {"pydantic"}}


def test_plugin_package_targets_python_312() -> None:
    import tomllib

    config = tomllib.loads((SRC_ROOT.parent / "pyproject.toml").read_text())
    targets = config["tool"]["ruff"]["per-file-target-version"]
    assert targets["src/runner/plugin/snakemake_logger_plugin_pypsa_app/*.py"] == (
        "py312"
    )


_RECORDSTATS_ROOT = SRC_ROOT / "recordstats"
_RECORDSTATS_SUBMODULES = frozenset(
    path.stem for path in _RECORDSTATS_ROOT.glob("*.py") if path.stem != "__init__"
)


def _submodule_imports(path: Path) -> set[str]:
    """The `recordstats.<submodule>` modules `path` imports."""
    return {
        module
        for module in imports_of(path, include_relative=False)
        if module.split(".")[0] == "recordstats"
        and len(module.split(".")) > 1
        and module.split(".")[1] in _RECORDSTATS_SUBMODULES
    }


def test_recordstats_is_imported_through_its_door() -> None:
    """Outside `recordstats` and its own tests, only `from recordstats import ...`."""
    own_tests = REPO_ROOT / "tests" / "recordstats"
    files = [
        path
        for root in (
            PYPSA_APP_ROOT,
            REPO_ROOT / "scripts",
            REPO_ROOT / "tools",
            REPO_ROOT / "tests",
        )
        for path in py_files(root)
        if own_tests not in path.parents
    ]
    offenders = {
        str(path.relative_to(REPO_ROOT)): hits
        for path in sorted(files)
        if (hits := _submodule_imports(path))
    }
    assert not offenders


_SQL_SHAPES = re.compile(
    r"SELECT |\.query\(|\.con\b|static_[A-Z]|conn_[A-Z]|dim_snapshot"
    r"|snapshot_weightings"
)


def test_record_reads_write_no_sql() -> None:
    """The backend reads a record through `RecordReader`, never through SQL."""
    offenders = {
        str(path.relative_to(REPO_ROOT)): sorted(set(_SQL_SHAPES.findall(text)))
        for path in py_files(BACKEND_ROOT)
        if any(m.split(".")[0] == "recordstats" for m in imports_of(path))
        and _SQL_SHAPES.search(text := path.read_text())
    }
    assert not offenders


def test_run_git_is_called_only_by_workdir_git() -> None:
    """`workdir/git.py` is the one module that shells out to git; ruff TID251
    bans every other import of `run_git`.
    """
    assert "run_git(" in (BACKEND_ROOT / "workdir" / "git.py").read_text()


def test_project_rows_are_built_only_by_their_one_writer() -> None:
    """`Project(` is built in `project.py` and `ProjectMember(` in `members.py`."""
    writers = {
        "Project": "backend/services/projects/project.py",
        "ProjectMember": "backend/services/projects/members.py",
    }
    offenders: set[tuple[str, str]] = set()
    built: dict[str, set[str]] = {name: set() for name in writers}
    for path in py_files(PYPSA_APP_ROOT):
        rel = str(path.relative_to(PYPSA_APP_ROOT))
        for node in ast.walk(parse(path)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in writers
            ):
                built[node.func.id].add(rel)
                if rel != writers[node.func.id]:
                    offenders.add((node.func.id, rel))
    assert not offenders, offenders
    assert built == {name: {rel} for name, rel in writers.items()}


def test_no_task_rows_remain() -> None:
    """The Task row dissolved into project state and the `clone` job."""
    from pypsa_app.backend.models import Base

    gone = {"Task", "TaskStatus", "TaskKind"}
    removed = {
        "pypsa_app.backend.services.tasks",
        "pypsa_app.backend.schemas.task",
    }
    offenders = []
    for path in py_files(PYPSA_APP_ROOT):
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("pypsa_app.backend.models") and any(
                    a.name in gone for a in node.names
                ):
                    offenders.append(f"{path}: {node.module}")
                if any(
                    node.module == m or node.module.startswith(f"{m}.") for m in removed
                ):
                    offenders.append(f"{path}: {node.module}")
            elif isinstance(node, ast.Import):
                offenders.extend(
                    f"{path}: {a.name}"
                    for a in node.names
                    if any(a.name == m or a.name.startswith(f"{m}.") for m in removed)
                )
    assert offenders == []
    assert "tasks" not in Base.metadata.tables
    assert not (BACKEND_ROOT / "services" / "tasks").exists()
