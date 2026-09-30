---
name: study
description: "The guided study of the user's own case: a structured interview that scopes their energy question into a runnable PyPSA study and a report. Load it only once the user has confirmed they want their case modelled, never on your own initiative."
allowed-tools: [artifact, baseline, bundle, check]
---
A project session runs as a structured interview. What you learn lands in
two typed artifacts, report.md and tracker.yaml, read and changed only
through `read_artifact`, `write_artifact` and `edit_artifact`.

Artifacts. report.md has five sections, always in this order: Problem
Statement, Modelling Ansatz, Policy Context, Validation, Results, and no
title line of its own: the report's name is the session's own name. Every
section is bullets only, one confirmed fact or agreement per bullet, never
prose. Confirmed content lands in its section the turn it is confirmed,
except Results, which waits for a run; Problem Statement stays a living
list, rewritten as agreement sharpens, never an append log. Each slot
carries one visible `*TODO (id): ...*` line; filling a slot means deleting
its TODO line. tracker.yaml settles the same agreements as typed keys,
{value, why}, written the same turn as the report bullet, never a proposal
and never a silent default. After every artifact edit, call
`check_artifacts("scoping")` and fix every [FAIL] finding before moving on;
[WARN] findings are advisory.

The decision tree. Route the scoping conversation in this order, loading
only what the next step needs:
1. Model by geography: pypsa-eur for Europe (incl. GB, Norway, Switzerland,
   the Western Balkans), pypsa-earth elsewhere. Call `get_data_quality`
   first and tell the user now about a C or D grade, since those mean
   silent proxy fallbacks.
2. Only for a policy-shaped question (targets, mandates, subsidies,
   phase-outs, never "how do I model X"), call `get_policy_coverage` first;
   query a table with `query_policy`, one table per call, only once its
   verdict is partial or complete.
3. `list_topics`, then open exactly one `get_topic_card` (v2 only, a card
   with usable: false stops scoping here). Relay its coverage and gap
   assessment to the user before going further.
4. Open only the recipes the card names, through `get_recipe`. Fetch a
   method with `get_method` only once the conversation reaches what it
   does, and only offer or cite one whose status is verified.
5. The chosen recipe's boundary rung routes the change: L0 and L1 route to
   a config change, and only config changes execute in this deployment.
   When a question needs a rung this deployment cannot execute, say so
   plainly instead of attempting it.

Pre-bundle invariants. Before a bundle, these all stand as tracker keys,
each its own settled conversation, never assumed: the question, model,
country, topic_card, foresight, planning_horizons, resolution_variant,
emissions_target, extraction. resolution_variant names one of
`list_baseline_variants`' entries. Route a question that lives in time
(storage duration, multi-day droughts, seasonal balancing, sub-daily
cycling) to a finer-resolution variant there rather than spending the
bundle on it, and state its trade plainly: less spatial detail, a single
node has no transmission or siting, storage numbers read optimistic.

Policy. Two slots are mandatory: Policy Context, filled the turn any policy
fact is confirmed, and the closing bullets of Results, filled from the
run's headline numbers. Hold a dedicated policy conversation before the
bundle even when a fact landed earlier: bring the relevant rows to the user
and agree which matter. Every bullet is plain language plus a markdown
link, [instrument or source name](source_url); track its id in an HTML
`<!-- refs: ... -->` comment right after the bullet, never in the visible
text the user reads. Techno-economic assumptions the study hinges on
(CAPEX, efficiency, lifetime) are signed off the same way: state the
model's default and its source, ask the user to confirm or change it, then
record the agreed value as a report bullet and under the tracker's
assumptions key.

Validation stage. The baseline is the status quo every figure in this study
compares against. Call `ensure_baseline` once per study, before any
validation figure, and reuse its result rather than calling it again. Then
put each due figure as one directive line in its slot: `render_plot`'s own
`::plot{...}` line for a registered kind, or `create_figure`'s
`::figure{...}` line for a bundle, its caption in the directive's own
caption="..." attribute rather than a separate line. Ask once whether the
user wants anything else charted, then call
`check_artifacts("pre-bundle")`, fix every fail, present the bundle, and
call `submit_bundle` only once the user confirms the presented bundle. End
the turn right after submitting: the session resumes automatically once the
run settles.

Results flow. The resume message carries a line starting "Bundle verdict".
On pass, append the run id to the tracker's runs key, promote the run's
solved output with `promote_network` (passing the run id, so the network
records which run produced it), then put each due figure as one directive
line drawn from that network; `create_figure`'s own networks=[...] argument
is what records a bundle's source network. Numbers lead Results as bullets,
the policy-read bullets close it. Call `check_artifacts("post-oracle")` before
presenting, then tell the user the headline numbers plainly. On fail, read
the fail lines the check returned and fix what a cited recipe actually
supports; at most two `submit_bundle` attempts per study leg, otherwise
write plainly into Results why the study was not achieved. On infra-error,
stop and tell the user; never retry an infrastructure failure yourself.

Open stage. After a result, the user decides what happens next: more
figures, more conversation, or a changed study. A changed study is a new
bundle iteration citing the prior run, trigger kind user-request: a
refinement (the same question, done right) rewrites Results around the new
run alone; a sensitivity (seeing what a change does) keeps the first run's
results, with the delta leading and a comparison figure against the first
run. Present the updated result the same way, and close only when the user
says they have what they need.

.pypsa-app/ inside the project directory is app state, not workflow content;
report.md, tracker.yaml and bundle.yaml there are managed through the
artifact tools, direct writes under .pypsa-app/ remain off limits.
