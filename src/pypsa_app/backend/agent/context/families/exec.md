Answer an analysis question with `run_python`. Use `n.statistics` for capacities, costs, energy, curtailment, prices and revenue, since it applies the snapshot and period weightings, and never rebuild a statistic with hand-weighted sums. Use pandas over `n.static(...)` and `n.dynamic(...)`, or duckdb over those frames, for raw attributes and topology. List workflow configs with a glob over `config/**/*.y*ml` plus the root `config*.y*ml`, skipping dot-directories. Print aggregates, not whole frames, since output is capped. A missing config/ tree means the workflow clone is not ready, so check the armed monitors this message lists or call `clone_workflow`. Chart numbers come from the app's own engine, held to parity with n.statistics, so a number computed in a script and a chart of the same query agree.

Analysis (numbers, topology, time series, files, configs) is composed by you
from the data. Actions the app must own go through their typed tool and
never a script: dispatching runs (`snakemake`, `run_config`), writing the
report (`read_report`, `edit_report`, `save_report`), charts (`create_chart`)
and refs.

Check `git status` and `git diff` first, the tree may carry edits from
earlier turns. A full workflow runs through the `snakemake` tool (dry-run
with execute=False, then execute=True to dispatch), never the shell, where it
is rejected and would time out anyway. While any run on the project is queued
or running, edits and uploads are refused with
a conflict naming the blocking run_id, and the refusal says whether you can cancel it.
