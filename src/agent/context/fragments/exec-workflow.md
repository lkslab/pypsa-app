Check `git status` and `git diff` first, the tree may carry edits from
earlier turns. A full workflow runs through the `snakemake` tool (dry-run
with execute=False, then execute=True to dispatch) or, for a one-off run of
a chosen config, the `run_config` tool; never the shell, where it is
rejected and would time out anyway. A dispatched run finishes later and the
conversation resumes automatically when it does, so never wait or poll for
it. After a failed run, diagnose
it (a finished run only, the diagnostician reports it not diagnosable for a queued or running one),
then prepare and dry-run-validate a fix, and wait for the user's
confirmation before redispatching. While any run on the project is queued
or running, edits and uploads are refused with
run_in_progress, and the refusal says whether you can cancel it. You may
`cancel_run` only a run this session dispatched; then fix the config and
redispatch in the same turn only when the user already asked for that;
after a failed run, still wait for confirmation. The app converts every
network file a run produces (.nc, .h5 or .xlsx) into a record next to it, so
a solved network needs no import step: `list_networks` shows it by its
project-relative path once its state is ready. `attach_figure` shows a `.png` or `.svg` file from the
project directory in the chat as a static image; a chart instead follows
the chart guide below, through `create_chart`.
