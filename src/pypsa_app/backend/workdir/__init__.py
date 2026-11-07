"""The one package that names the project root, the containment guard and the layout.

Callers may use a path it returned but never join into the layout or restate its
names, which `tests/structure/test_layering.py` enforces. The agent layer may not
import it (#297). `workdir.git` is the one module that shells out to git.
"""
