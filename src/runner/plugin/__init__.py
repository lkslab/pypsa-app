"""The standalone logger plugin's source files, as package data.

`runner.events` imports the package's `events.py`, which runs the handler `__init__`,
so `snakemake-interface-logger-plugins` is a core dependency. Snakemake itself loads
the deployed copy under the workflow's pixi environment, as a package because
`snakemake_interface_common` skips flat modules on `PYTHONPATH`.
"""

from __future__ import annotations

from importlib import resources

LOGGER_PACKAGE = "snakemake_logger_plugin_pypsa_app"
STORAGE_PACKAGE = "snakemake_storage_plugin_pypsa_app"
SNAPSHOT_PACKAGE = "pypsa_app_snapshot"


def plugin_files(package: str) -> dict[str, str]:
    """The `package`'s `*.py` files, deployed relative path to text, sorted by name."""
    root = resources.files(__name__).joinpath(package)
    return {
        f"{package}/{entry.name}": entry.read_text(encoding="utf-8")
        for entry in sorted(root.iterdir(), key=lambda e: e.name)
        if entry.name.endswith(".py")
    }
