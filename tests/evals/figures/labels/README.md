# Figure timing labels

One YAML per labelled conversation, read by `scripts/figure_replay.py`
(format: `services/agent/figures/replay.py::load_spec`). A label names, per
candidate row id `<network path>#<plot slug>`, the ideal assistant turn and
an acceptable window, or `never`. Record a conversation with a solved network
in play, mark the moments a network arrived (`seed`) or a run finished
(`event`), then label every catalogue plot of that network. The replay runs
under the live condition: only the messages before each reply.

No conversation is labelled yet: the shipped scenarios hold either a network
(`imported-network`) or a conversation (`consultant-deep`), not both.
