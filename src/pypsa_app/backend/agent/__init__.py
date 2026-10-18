"""The assistant loop for pypsa-app.

Runs inside the worker as the `turn` and `cell_run` job runners (`runners.py`),
calling services directly with the turn's own `Access`. It talks to exactly two
things, the services and the LLM provider.
"""
