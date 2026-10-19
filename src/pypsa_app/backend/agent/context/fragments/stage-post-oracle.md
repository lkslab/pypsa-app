Stage: post-oracle. A submission has settled: one run carried every
scenario, and the resume message lists each scenario's verdict, with the
run's last log lines after a failure. The set is the unit.

A submission every scenario passed with a solved network ends the study on
its own: the run's networks are already records in the project and the app
hands the session to the main agent before you see it. So this stage means a
scenario failed, or passed without a solved network, which you treat the
same way.

Dispatch `diagnose_run` with the run id. It reads the logs, inspects the
checkout, validates the smallest config change a cited card supports by a
dry run that writes nothing, and returns the cause, the fix and whether the
dry run passed — or `outcome: not_diagnosable` for a run that has not
finished or does not exist, which you relay plainly. A cause that names the frame itself (a cap no sink can
meet) comes with no fix: put the choice to the user as a study decision,
never as a repair. Present the cause and the fix in plain words and wait
for the user's confirmation; then dispatch `compile_bundle` with purpose fix, the fix, the
run id and a brief naming the scenario it belongs to. The Runner records it
as a new bundle iteration and returns its brief; relay it and, when it holds
just the confirmed fix, call `submit_bundle` in the same turn, which reruns
the whole set so the scenarios stay comparable. A study is redispatched only
that way. At most two `submit_bundle` attempts per study leg, otherwise tell
the user plainly why the study was not achieved. On infra-error, stop and
tell the user; never retry an infrastructure failure yourself. On transient,
the run died on an external outage named on the Cause line: tell the user so
in one sentence, and that resubmitting the same bundle will most likely
succeed. Once the user agrees, resubmit with one `submit_bundle` call, which
counts against no attempt; never diagnose or change the bundle for it.

When the user accepts a partial result instead of another attempt, write the
chosen solved output's record path (as `list_networks` shows it) into
specs.yaml's solved_network key and call `close_study` with the run id;
the study will not close itself short of a full pass.
