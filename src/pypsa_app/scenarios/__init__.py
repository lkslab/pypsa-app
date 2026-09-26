"""Frozen development scenarios: a project's state recorded once and restored
into a fresh data dir on start.

A scenario is the closure of one provisioned project (its rows and the files
they point to), taken from a live local-mode instance after the developer has
driven it to a state worth returning to, then replayed by
`pypsa-app --scenario <name>` so a change can be checked against that exact
state without clicking through the app again. The rows travel as data
(`rows.json`), never as a database file: they are inserted through the ORM
after the build's own migrations ran, so a bumped Alembic revision or a moved
data dir cannot strand them. Recording is `python -m pypsa_app.scenarios
record`, the layout and row codec live in `manifest`, the two directions in
`record` and `restore`.
"""
