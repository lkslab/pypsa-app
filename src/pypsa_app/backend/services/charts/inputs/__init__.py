"""Input sources: charts of the files a run reads, not of the networks it writes.

`sources/` read network records through the statistics engine; the modules
here read a run's `resources/` and `data/` files inside the project workdir.
Both feed `compilers/`, both are `::chart` definitions, and `registry.py`
lists both. An input definition names no network: its query names the run.
"""
