"""The one package that names the project root, the containment guard and the layout.

It owns the app's own layout: everything under `.pypsa-app/`, every `*.record/`
and `networks/`. Any module may open, stat, list or write a path this package
returned, and may read the checkout's own files under a root it was handed, but
never joins into the layout or restates its names. Callers import the module
they mean; the package exports nothing.
"""
