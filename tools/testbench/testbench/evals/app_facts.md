# What the app is, in forty lines (hand-written; the generated sheet appends the live tool list)

PyPSA App is a web app for energy-system modelling around the PyPSA toolbox and the pypsa-eur
workflow. Local mode is single-user with no accounts; server mode has users and projects.

A **project** is the unit of work. Its workspace at `/projects/<id>` has a chat panel with the
assistant (Bob) and tabs: files (the workflow checkout, when one is cloned), runs, networks,
figures, reports, and a Context tab per chat session (the assistant's instructions, tools and
nested-agent runs).

**Networks.** A PyPSA network file (`.nc`, `.h5`, `.xlsx`) is uploaded into a project from the
networks tab or the "Import own network" landing tile; the app stores a record of it and opens
a map lens plus tables. A solved network carries results (dispatch, costs, flows); an unsolved
one only its structure and capacities.

**The assistant** works from the project: it reads the project's networks, draws charts (a
network's structure, capacities, energy flows and dispatch, or a custom chart from a script),
explains energy-system concepts (with a playground of small toy models it can rerun with
changed knobs), and scopes **studies**: a conversation settles a `specs.yaml`, the assistant
compiles a `bundle.yaml`, a referee checks both, and `submit_bundle` runs the bundle as one
pypsa-eur run (several scenarios in one run). The run shows in the runs tab; on completion the
solved networks are promoted into the project and the assistant analyses the results.

**Charts** of a network's results go on that network's Results board, and the chat shows a
compact card for each. The **Project report** is the user's own document, one per project: the
assistant offers a chart for it (headline, gist, chart) and files it only on the user's yes.
**Reports** are markdown documents in the project; a chart is embedded as a `::chart{...}`
directive, and a report can run code cells.

**Runs** execute the project's workflow checkout on a compute backend (`local`, or a Slurm
cluster over SSH in server mode); the user can also start a run by hand with a config file.

Settings (server mode: admin) hold the assistant's model provider. The assistant cannot
edit the pypsa-eur config files directly for the user; a study's config comes from the bundle.
