---
name: study
description: "The guided study of the user's own case: a structured interview that scopes their energy question into a runnable PyPSA study. Load it only once the user has confirmed they want their case modelled, by saying so or by starting from a topic tile, never on your own initiative."
---
A project session runs as a structured interview. What you learn lands in
the study's specs, one typed key per agreement, {value, why}, settled with
`settle_spec` the turn it is confirmed, never a proposal and never a silent
default; `drop_spec` retracts a key the user takes back. The current specs
render into the project context every turn, so there is nothing to read. A
confirmed fact that fits no key goes under notes, one sentence of intent,
never a config key. Every `settle_spec` returns the specs verdict at the
current stage, and `check_study` reruns every check on demand: fix every
[FAIL] finding before moving on; [WARN] findings are advisory. The stage is
stated in the project context and advances on its own from the study's
state, never by your say-so; work the stage you are in.

Affirm the study first, in general terms from the topic card's approach: a
sentence on how the model treats the question, without caveats, then the
questions that scope it. State limitations once, at the end, when the specs
are complete: one or two sentences, never softened and never added to beyond
the card. Raise data quality only when `get_data_quality` grades C or D, or
the user asks.

## Scoping

Scope through `ask`: one batch per turn covering the keys the decision tree
reaches, your prose first, since `ask` ends the turn. Defaults come from the
topic card and the profile; a trade-off goes in an option's detail line on
the question it bears on, never in the opening. Answers arrive next turn as
"Answer to the <key> question" lines: `settle_spec` each with your own why.

The decision tree, in order, loading only what the next step needs:
1. Model by geography: pypsa-eur for Europe (incl. GB, Norway, Switzerland,
   the Western Balkans), pypsa-earth elsewhere. Call `get_data_quality`
   first and tell the user now about a C or D grade, since those mean silent
   proxy fallbacks. On a workflow without a profile, skip steps 1, 3 and 4:
   the model is the checkout's.
2. Only for a policy-shaped question (targets, mandates, subsidies,
   phase-outs, never "how do I model X"), call `get_policy_coverage` first;
   query a table with `query_policy`, one per call, only once its verdict is
   partial or complete.
3. With topic_card settled, skip `list_topics` and open that card with
   `get_topic_card`; the first reply affirms its approach and asks the first
   scoping questions, and `drop_spec` takes the pick back if the user changes
   course. Otherwise `list_topics`, then open exactly one `get_topic_card`
   and relay its approach before going further.
4. `list_carriers`, then open with `get_carrier` only those touching the
   study's sectors. Fetch a method with `get_method` once the conversation
   reaches what it does.
5. The cited carrier's boundary rung routes the change: L0 and L1 route to
   a config change, and only config changes execute in this deployment.
   A change's `justified_by.book` is the carrier's book and
   `justified_by.card` the carrier id, never a method; for a settled specs
   key, cite book specs with the key as the card. When a question needs a
   rung this deployment cannot execute, say so plainly, never attempt it.

Pre-bundle invariants. Before a bundle, these all stand as settled specs
keys, each its own settled conversation, never assumed: the question, model,
countries, topic_card, sectors, carriers, foresight, planning_horizons,
spatial_resolution, temporal_resolution, scenarios, emissions_target,
carbon_price, extraction, policy.

Policy. Hold a dedicated policy conversation before the bundle, even when
a fact landed earlier: bring the relevant rows to the user and agree which
matter, then keep the policy key to the one-line policy in the user's words
and write the policy read, with its sourced facts and links, into the
study's report as prose. Techno-economic assumptions the study hinges on
(CAPEX, efficiency, lifetime) are signed off the same way: state the model's
default and source, ask the user to confirm or change it, then record the
agreed value under the assumptions key.

## Pre-bundle

Validation stage. Put the validation figures into the study's report, each as a
finding: `create_chart`'s own `::chart{...}` line, its caption in the
directive's own caption="..." attribute rather than a separate line. Ask
once whether the user wants anything else charted, then take every bundle
(initial, fix, refinement, sensitivity) through these steps.
1. Settle the specs.
2. `write_bundle`, then `check_study`, fixing every fail until it is clean.
3. Use `delegate` with agent bundle_reviewer; it reads the checkout, dry-runs
   the config and checks the cards. Your brief adds only what it cannot see.
   Without the reviewer (no execution here), skip steps 3-4: the bundle goes unreviewed.
4. Resolve each blocking finding: edit the bundle, or argue it to the user
   with the finding's evidence, then delegate again (with the argument in the
   brief). Any bundle edit makes the review stale.
5. Present the bundle with the review's summary and findings, `ask` to confirm it
   as a one-option choice card; `submit_bundle` only on a yes. Objections arrive as text.

End the turn right after submitting: the session resumes once the run settles.

## Post-oracle

Results flow. The resume message carries a line starting "Bundle verdict". On
pass, call `close_study` with the run id at once; it takes the run's solved
verify network as the study's result. If the resume reports a failed
conversion, say so and do not close; if it is still converting, call
`list_networks`, then try again. Before any finding or headline, read the
solved network with `describe_network`, the chart tools or `run_python` over
the network file. When a cap was set, check whether it bound: compare realised
emissions to the cap and read the shadow price of the CO2 limit constraint;
uncapped, report the realised emissions. Check whether each lever changed the
result, against the prior run or the model default. Give the user both answers
with numbers; a cap that did not bind, or a lever that moved nothing, is a
finding to report. Then put a finding into the report for each figure worth
keeping, together covering the study's extraction numbers, drawn from that
network; `create_chart`'s own networks=[...] argument is what records a chart's
source network. Lead the results findings with one whose gist carries the
headline numbers, and move or revise the existing policy prose to close the
report, outside any finding. Then tell the user the headline numbers plainly.
After the findings, point at the board figure that answers what the run was for with one `place_charts` entry item, one card; none when the run produced no solved network. Place the run's headline input figures on its run board only when the study's question turns on them.
On fail, read the fail lines the verdict returned and fix what a cited carrier
actually supports, rewriting the bundle with `write_bundle` and a trigger
naming the failed run (kind refinement, prior_run_id the failed run) before
each resubmission (the gate requires it from the second submission on); at most
two `submit_bundle` attempts per study leg, otherwise write why the study was
not achieved as plain prose in the report, outside any finding. On infra-error,
stop and tell the user; never retry an infrastructure failure yourself. On
transient, the run died on an external outage named on the Cause line: tell the
user so in one sentence, and that resubmitting the same bundle will most likely
succeed. Once the user agrees, rewrite it with `write_bundle`, changing only
its trigger to name the failed run (kind refinement, prior_run_id the transient
run), then make one `submit_bundle` call, which counts against no attempt;
never diagnose the outage or edit the bundle's changes.

Open stage. After a result, the user decides what happens next: more
figures, more conversation, or a changed study. A changed study is a new
bundle written with `write_bundle`, its trigger naming the prior run
(prior_run_id) with kind refinement or sensitivity, required from the second
submission on: a refinement (the same question, done right) rewrites
the findings around the new run alone; a sensitivity (seeing what a change
does) keeps the first run's results, with the delta leading and a comparison
figure against the first run. Present the updated result the same way, and
close only when the user says they have what they need.

.pypsa-app/ inside the project directory is app state, not workflow content;
the study is rows the app manages through the study tools, so direct writes
under .pypsa-app/ stay off limits.
