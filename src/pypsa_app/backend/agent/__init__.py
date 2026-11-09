"""The assistant loop for pypsa-app.

Runs inside the worker as the `turn` job runner (`turn_job.py`),
calling services directly with the turn's own `Access`.

The worker is trusted like the api, and the agent's own Python tools are trusted
code, not model output. No service acts without an `Access`. The agent resolves a
fresh one per call and passes it to the service, which checks the role. The agent
layer imports nothing below services (the `agent-above-services` import contract),
so it cannot reach the database, models or auth directly. A worker limited to turns
and cell runs (`WORKER_KINDS`) needs no backends file and holds no cluster keys.
Only code the model writes crosses into the sandbox.
"""
