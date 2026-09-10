"""Access to the standalone logger plugin's source, as package data.

The plugin module (`snakemake_logger_plugin_pypsa_app.py`) is not imported
from here or anywhere else in `pypsa_app`/`snakedispatch`. It is copied by the
launcher into a run's control directory and imported by Snakemake, running
under the workflow's own pixi environment, which may be a different Python
than this process. `plugin_source` hands back its text so the caller can
write it out, nothing here executes it.

It ships here as a single standalone module, but it must be *deployed* as a
package: `snakemake_interface_common`'s plugin registry walks
`pkgutil.iter_modules()` and skips anything that is not a package, so a flat
`snakemake_logger_plugin_pypsa_app.py` on `sys.path`/`PYTHONPATH` is silently
never registered. `DEPLOYED_PLUGIN_PATH` is the relative path the launcher
must write the source to under a run's `plugin/` control directory for
Snakemake to discover it.
"""

from __future__ import annotations

from importlib import resources

PLUGIN_FILENAME = "snakemake_logger_plugin_pypsa_app.py"
DEPLOYED_PLUGIN_PATH = "snakemake_logger_plugin_pypsa_app/__init__.py"


def plugin_source() -> str:
    """The plugin module's source text, read from package data."""
    return (
        resources.files(__name__).joinpath(PLUGIN_FILENAME).read_text(encoding="utf-8")
    )
