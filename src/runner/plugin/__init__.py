"""Access to the standalone logger plugin's source, as package data.

The plugin package (`snakemake_logger_plugin_pypsa_app/`) is not imported
from here or anywhere else in `pypsa_app`/`runner`. The runner copies it
into a run's control directory and Snakemake imports it, running under the
workflow's own pixi environment, which may be a different Python than this
process. `plugin_files` hands back the text of each file so the caller can
write them out, nothing here executes them.

It must be *deployed* as a package: `snakemake_interface_common`'s plugin
registry walks `pkgutil.iter_modules()` and skips anything that is not a
package, so a flat module on `sys.path`/`PYTHONPATH` is silently never
registered. The keys of `plugin_files` are the relative paths the runner
writes under a run's `plugin/` control directory.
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
