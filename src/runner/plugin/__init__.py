"""The standalone logger plugin's source files, as package data.

`runner.events` imports the package's `events.py`, which runs the handler `__init__`,
so `snakemake-interface-logger-plugins` is a core dependency. Snakemake itself loads
the deployed copy under the workflow's pixi environment, as a package because
`snakemake_interface_common` skips flat modules on `PYTHONPATH`.
"""

from __future__ import annotations

from importlib import resources

DEPLOYED_PACKAGE = "snakemake_logger_plugin_pypsa_app"


def plugin_files() -> dict[str, str]:
    """The package's `*.py` files, deployed relative path to text, sorted by name."""
    package = resources.files(__name__).joinpath(DEPLOYED_PACKAGE)
    return {
        f"{DEPLOYED_PACKAGE}/{entry.name}": entry.read_text(encoding="utf-8")
        for entry in sorted(package.iterdir(), key=lambda e: e.name)
        if entry.name.endswith(".py")
    }
