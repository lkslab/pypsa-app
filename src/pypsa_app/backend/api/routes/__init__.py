"""HTTP routes: thin adapters over services.

Queries, commits and refusals belong to a service; a route returns what one
service call returns. `services/accounts/auth.py` and `users.py` are the
reference shape.
"""
