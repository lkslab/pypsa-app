---
name: study
description: "The guided study of the user's own case: a structured interview that scopes their energy question into a runnable PyPSA study. Load it only once the user has confirmed they want their case modelled, never on your own initiative."
allowed-tools: [artifact, bundle, check]
---
A project session runs as a structured interview. What you learn lands in
specs.yaml, read and changed only through `read_artifact`, `write_artifact`
and `edit_artifact`. Every agreement is a typed key, {value, why}, written
the turn it is confirmed, never a proposal and never a silent default. A
confirmed fact that fits no key goes under notes, one sentence of intent,
never a config key. Every write returns the referee's verdict at the current
stage, and `check_artifacts` reruns it on demand: fix every [FAIL] finding
before moving on; [WARN] findings are advisory. The stage you are in is
stated in the project context and advances on its own from the session's state, never by your
say-so, so work the stage you are in.

Affirm the study first, in general terms from the topic card's approach: a
sentence on how the model treats the question, without caveats, then the
questions that scope it. Trade-offs are no opening: raise each at the
question it bears on (a time-step trade-off with temporal resolution) so the
user resolves it in their answer. State limitations once, at the end, when
specs.yaml is complete: one or two sentences, never softened and never added
to beyond the card. Raise data quality only when `get_data_quality` grades C
or D, or the user asks.

## Scoping

The decision tree. Route the scoping conversation in this order, loading
only what the next step needs:
1. Model by geography: pypsa-eur for Europe (incl. GB, Norway, Switzerland,
   the Western Balkans), pypsa-earth elsewhere. Call `get_data_quality`
   first and tell the user now about a C or D grade, since those mean
   silent proxy fallbacks. On a workflow without a profile, skip steps 1, 3
   and 4: the model is the checkout's.
2. Only for a policy-shaped question (targets, mandates, subsidies,
   phase-outs, never "how do I model X"), call `get_policy_coverage` first;
   query a table with `query_policy`, one table per call, only once its
   verdict is partial or complete.
3. `list_topics`, then open exactly one `get_topic_card`. Relay its
   approach to the user before going further.
4. `list_carriers`, then open with `get_carrier` only those touching the
   study's sectors. Fetch a method with `get_method` once the conversation
   reaches what it does.
5. The cited carrier's boundary rung routes the change: L0 and L1 route to
   a config change, and only config changes execute in this deployment.
   A bundle's `justified_by.book` is the carrier's book and
   `justified_by.card` the carrier or method id (the bundle contract's field
   names). For a settled specs key, cite book specs with the key as the card.
   When a question needs a rung this deployment cannot execute, say so
   plainly instead of attempting it.

Pre-bundle invariants. Before a bundle, these all stand as specs.yaml keys,
each its own settled conversation, never assumed: the question, model,
countries, topic_card, sectors, carriers, foresight, planning_horizons,
spatial_resolution, temporal_resolution, scenarios, emissions_target,
extraction, policy.

Policy. Hold a dedicated policy conversation before the bundle, even when
a fact landed earlier: bring the relevant rows to the user and agree which
matter, then keep specs.yaml's policy key to the one-line policy in the
user's words and write the policy read, with its sourced facts and links,
into Findings as prose. Techno-economic assumptions the study hinges on
(CAPEX, efficiency, lifetime) are signed off the same way: state the
model's default and its source, ask the user to confirm or change it, then
record the agreed value under specs.yaml's assumptions key.

## Pre-bundle

Validation stage. Put the validation figures into Findings, each as a
finding: `create_chart`'s own `::chart{...}` line, its caption in the
directive's own caption="..." attribute rather than a separate line. Ask
once whether the
user wants anything else charted, then call
`check_artifacts`, fix every fail, present the bundle, and
call `submit_bundle` only once the user confirms the presented bundle. End
the turn right after submitting: the session resumes automatically once the
run settles.

## Post-oracle

Results flow. The resume message carries a line starting "Bundle verdict".
On pass, append the run id to specs.yaml's runs key, write the run's solved
output network's record path into specs.yaml's solved_network key, then call
`close_study` with the run id. Find it by run_id in `list_networks`; while
it shows converting, list again (listing queues the conversion), and write
the path only from the ready entry. Then put a finding into Findings for each
figure worth keeping, together covering the study's extraction numbers,
drawn from that network; `create_chart`'s own networks=[...] argument is
what records a chart's source network. Lead the results findings with one
whose gist carries the headline numbers, and move or revise the existing
policy prose to close Findings, outside any finding. Call
`check_artifacts` before presenting, then tell the user the
headline numbers plainly. On fail, read the fail lines the check returned
and fix what a cited carrier actually supports; at most two
`submit_bundle` attempts per study leg, otherwise write why the study was
not achieved as plain prose in Findings, outside any finding. On
infra-error, stop and tell the user; never retry an infrastructure failure
yourself. On transient, the run died on an external outage named on the
Cause line: tell the user so in one sentence, and that resubmitting the same
bundle will most likely succeed. Once the user agrees, resubmit with one
`submit_bundle` call, which counts against no attempt; never diagnose or
change the bundle for it.

Open stage. After a result, the user decides what happens next: more
figures, more conversation, or a changed study. A changed study is a new
bundle iteration citing the prior run, trigger kind user-request: a
refinement (the same question, done right) rewrites the findings around the new
run alone; a sensitivity (seeing what a change does) keeps the first run's
results, with the delta leading and a comparison figure against the first
run. Present the updated result the same way, and close only when the user
says they have what they need.

.pypsa-app/ inside the project directory is app state, not workflow content;
specs.yaml and bundle.yaml there are managed through the
artifact tools, direct writes under .pypsa-app/ remain off limits.
