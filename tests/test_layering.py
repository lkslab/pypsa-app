"""Structural layering rules, pinned so they cannot drift back.

`imports_of` is the one primitive every rule here is built from: an AST walk
over a module's `import`/`from ... import` statements, so a rule is checked
without actually importing the module (and paying for its side effects, or
requiring its optional dependencies to be installed) under test. Later tasks
in this phase add more rules against the same helper.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parent.parent / "src"
PYPSA_APP_ROOT = SRC_ROOT / "pypsa_app"
BACKEND_ROOT = SRC_ROOT / "pypsa_app" / "backend"
SNAKEDISPATCH_ROOT = SRC_ROOT / "snakedispatch"

# Layers below the API: none of them may know FastAPI exists, or reach up into
# the routing layer that translates a DomainError to HTTP.
LOWER_LAYERS = (
    "services",
    "tasks",
    "filters",
    "utils",
    "schemas",
    "observability",
    "referee",
    "process",
)


def imports_of(path: Path) -> set[str]:
    """The dotted module names `path` imports, via `import` and `from ... import`.

    Returns the module named in the statement itself (`import a.b` -> `"a.b"`,
    `from a.b import c` -> `"a.b"`), plus, for a `from` import, each imported
    name appended to it (`from a.b import c` -> also `"a.b.c"`) — so `from
    pypsa_app.backend import api` is caught by a rule matching
    `pypsa_app.backend.api`, not just one matching the bare `pypsa_app.backend`
    package.
    """
    tree = ast.parse(path.read_text(), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def _python_files(package: str) -> list[Path]:
    directory = BACKEND_ROOT / package
    return sorted(directory.rglob("*.py")) if directory.is_dir() else []


def names_and_attrs_of(path: Path) -> set[str]:
    """Every bare name and attribute access `path` contains.

    `ast.Name.id` catches a plain reference (`workdir_root`, a local or a
    parameter), `ast.Attribute.attr` catches `settings.projects_path`-style
    access — together the one AST walk a rule needs to prove an identifier
    never appears in a module, independent of how it is reached.
    """
    tree = ast.parse(path.read_text(), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
    return found


def _matches(modules: set[str], *prefixes: str) -> set[str]:
    """The subset of `modules` that is one of `prefixes` or a submodule of one."""
    return {
        m for m in modules if any(m == p or m.startswith(f"{p}.") for p in prefixes)
    }


def test_lower_layers_never_import_the_api_layer_or_fastapi() -> None:
    """Services, tasks, filters, utils, schemas, observability, referee and
    process are below the API: they raise DomainError subclasses and never
    see fastapi.HTTPException, Request or Depends.
    """
    offenders = {
        str(path.relative_to(BACKEND_ROOT)): hits
        for package in LOWER_LAYERS
        for path in _python_files(package)
        for hits in [_matches(imports_of(path), "fastapi", "pypsa_app.backend.api")]
        if hits
    }
    assert not offenders, offenders


# The only route module a route may import: the shared turn-token dependency
# every agent back-channel route takes, one level below the resource routes
# that use it.
_ROUTES_ROOT = "pypsa_app.backend.api.routes"
_ALLOWED_ROUTE_IMPORT = f"{_ROUTES_ROOT}.agent.backchannel.auth"


def test_routes_never_import_other_route_modules() -> None:
    """A route delegates to a service or a shared `api/utils/` helper, never to
    another route module. `__init__.py` aggregators (which wire sub-routers
    into one `router`) and the shared backchannel turn-token dependency are
    the two sanctioned exceptions.
    """
    offenders = {}
    for path in _python_files("api/routes"):
        if path.name == "__init__.py":
            continue
        route_imports = _matches(imports_of(path), _ROUTES_ROOT)
        offending = route_imports - _matches(route_imports, _ALLOWED_ROUTE_IMPORT)
        if offending:
            offenders[str(path.relative_to(BACKEND_ROOT))] = offending
    assert not offenders, offenders


# The workdir path is resolved exactly once, in project_workdir.py. Everywhere
# else derives it from a value that module already handed back (a Project's
# resolved dir, an HpcRunSpec's workdir, a ProjectDirInfo's workdir), never
# from these raw settings again.
_WORKDIR_ROOT_NAMES = frozenset({"projects_path", "projects_root", "workdir_root"})
_WORKDIR_ROOT_ALLOWED_FILES = frozenset(
    {
        "pypsa_app/backend/settings.py",
        "pypsa_app/backend/services/project_workdir.py",
    }
)


_RUNS_PATH_NAME = frozenset({"runs_path"})
_RUNS_PATH_ALLOWED_FILES = frozenset(
    {
        "pypsa_app/backend/settings.py",
        "pypsa_app/backend/services/run_storage.py",
    }
)


def test_runs_path_is_confined_to_settings_and_run_storage() -> None:
    """`runs_path` never appears outside the two modules allowed to read it:
    `run_storage.py` is the only reader, every caller goes through a run id
    instead (`run_dir`, `console_log_path`, ...)."""
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for path in sorted(PYPSA_APP_ROOT.rglob("*.py"))
        if str(path.relative_to(SRC_ROOT)) not in _RUNS_PATH_ALLOWED_FILES
        for hits in [names_and_attrs_of(path) & _RUNS_PATH_NAME]
        if hits
    }
    assert not offenders, offenders


def test_workdir_root_names_are_confined_to_settings_and_project_workdir() -> None:
    """`projects_path`/`projects_root`/`workdir_root` never appear outside the
    two modules allowed to read them, across the whole backend, the agent
    service, and snakedispatch.
    """
    packages = (
        SRC_ROOT / "pypsa_app",
        SRC_ROOT / "agent",
        SRC_ROOT / "snakedispatch",
    )
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for package in packages
        for path in (sorted(package.rglob("*.py")) if package.is_dir() else [])
        if str(path.relative_to(SRC_ROOT)) not in _WORKDIR_ROOT_ALLOWED_FILES
        for hits in [names_and_attrs_of(path) & _WORKDIR_ROOT_NAMES]
        if hits
    }
    assert not offenders, offenders


# Only the local adapter may reach into the launcher's own internals; every
# other module reaches the launcher through the ComputeBackend seam
# (snakedispatch.models and snakedispatch.control carry no such internals and
# are unrestricted).
_LAUNCHER_INTERNAL_MODULES = (
    "snakedispatch.backend",
    "snakedispatch.transports",
    "snakedispatch.transport",
    "snakedispatch.config",
)
_LOCAL_ADAPTER_FILE = "pypsa_app/backend/services/compute/local.py"


def test_launcher_internals_are_confined_to_the_local_adapter() -> None:
    """`snakedispatch.backend`/`transports`/`transport`/`config` appear only
    in the local `ComputeBackend` adapter. Everywhere else in `pypsa_app`
    speaks the launcher only through the `ComputeBackend` protocol.
    """
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for path in sorted(PYPSA_APP_ROOT.rglob("*.py"))
        if str(path.relative_to(SRC_ROOT)) != _LOCAL_ADAPTER_FILE
        for hits in [_matches(imports_of(path), *_LAUNCHER_INTERNAL_MODULES)]
        if hits
    }
    assert not offenders, offenders


def test_launcher_never_imports_the_app() -> None:
    """The launcher (`src/snakedispatch`) is a standalone service. `pypsa_app`
    imports it, never the other way round, and it never reaches into the
    assistant's `agent` package either.
    """
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for path in sorted(SNAKEDISPATCH_ROOT.rglob("*.py"))
        for hits in [_matches(imports_of(path), "pypsa_app", "agent")]
        if hits
    }
    assert not offenders, offenders


def test_plugin_module_is_standalone() -> None:
    """The logger plugin is copied into a run's control directory and
    imported by Snakemake under the workflow's own pixi environment, which
    may not have `pypsa_app` or even the app's Python version on it. It may
    import only the standard library and `snakemake_interface_logger_plugins`.
    """
    plugin_path = SNAKEDISPATCH_ROOT / "plugin" / "snakemake_logger_plugin_pypsa_app.py"
    allowed_top_level = set(sys.stdlib_module_names) | {
        "snakemake_interface_logger_plugins"
    }
    offenders = {
        module
        for module in imports_of(plugin_path)
        if module.split(".")[0] not in allowed_top_level
    }
    assert not offenders, offenders
