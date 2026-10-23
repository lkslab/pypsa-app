"""The figure ranker's pure core: which result charts to show unasked, and when.

Three layers, none of them touching the database or a provider: `candidates`
(layer 0, a deterministic prior over the ledger rows that apply), `questions`
and `digest` (layer 1, the decision questions and the state they are asked
over, provider-neutral), and `gate` (layer 2, an expected-utility gate with an
interruption cost). The ledger, the board, the decision log and the provider
binding live beside this package and feed it plain values; `agent/` binds the
decision call. Nothing here imports from `agent/` (the `backend-layers`
contract in pyproject.toml).
"""
