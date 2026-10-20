"""The one package that names the project root, the containment guard and the layout.

It owns the app's own layout: everything under `.pypsa-app/`, every `*.record/`
and `networks/`. Any module may open, stat, list or write a path this package
returned, and may read the checkout's own files under a root it was handed, but
never joins into the layout or restates its names. The runner and the exec host
build control dirs under their own `APP_DIR` contract, and two containment
guards exist by design: this package's (`tree`) and the runner's. The agent
layer may not import this package, so its own resolver is #297's conformance
item. `tests/test_layering.py` enforces the rule. Callers import the module they
mean; the package exports nothing.
"""
