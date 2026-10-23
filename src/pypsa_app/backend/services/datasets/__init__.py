"""The dataset store: raw pypsa-eur datasets the input plots read, kept by the app.

pypsa-eur retrieves its raw datasets (land cover, power plants, the prebuilt
grid, ...) into each workdir's `data/<dataset>/<source>/<version>/`, and on a
cluster backend those never come back to the hub. The input plots need them
before any run exists, so the app keeps its own copy, one folder per dataset
version under `<data dir>/cache/datasets/`, separate from Snakemake's output
cache: different key, different owner, and often a different machine.

A dataset's identity and version come from the pinned fork's own table
(`data/versions.csv`) and default config (`versions.py`); `registry.py` names
the datasets the app keeps; `store.py` lays them out with a manifest per
version; `fetch.py` fills them from a backend's `.datasets/` folder or the
data.pypsa.org archive (lkslab/pypsa-app#496).
"""
