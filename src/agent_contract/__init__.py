"""The wire contract shared by the backend and the agent service.

Needs only the standard library, pydantic, yaml and `runner.percall.models`,
so neither side imports the other's code to agree on a request, an error code
or a knowledge card.
"""
