---
methods:
- id: co2-budget
  role: the frame the B2 CO2 benefit lives in — under the shipped default the cap
    binds, so an asset's emissions delta is ~0 by construction and its value shows
    up in B1 through the CO2 shadow price; settle emissions_target against this card
    before reading B2, and say whether the pair runs sector-coupled or power-only
- id: existing-fleet
  role: the reference grid's substrate — control which pre-built fleet the with/without
    pair sees before trusting any delta
- id: single-asset-cba
  role: 'the headline: PINT/TOOT run set against the fixed reference; B1 system-cost,
    B2 CO2 and B3 RES deltas monetise the asset mechanically, its own capex compared
    off-model'
- id: multi-scenario
  role: the guideline's scenario dimension — repeat the with/without pair across demand/CO2
    variants with harmonised collection to show the case holds beyond one future
- id: pathway-myopic
  role: the timing dimension — does the benefit persist across horizons as the system
    decarbonises around the asset
defaults:
- aspect: overnight-foresight
  is: 'one target year, all capacity decided at once (foresight: overnight); the CBA
    run set inherits it'
  note: reach for a pathway method only when timing is the question — a single-horizon
    benefit does not need one.
- aspect: transmission-expansion
  is: the shipped config co-optimises line/link expansion under transmission_limit,
    so the rest of the grid adapts around the assessed asset; the asset itself is
    pinned non-extendable by the CBA method
  note: a strict fixed-reference-grid reading wants expansion frozen — see the transmission-expansion-projects
    carrier card for the levers.
---

## Approach

One of pypsa-eur's strongest topics, and since the single-asset-cba method landed the canonical study is a verified mechanical pipeline, not a sketch of steps: declare the asset (any component, or a composite like bus + conversion link + load), solve reference and perturbed variants with the model's own solver, and B1/B2/B3 fall out direction-signed against the reference, with real TYNDP/NEP candidates loadable via transmission_projects when the asset is a listed project. The intervention is not confined to supply: a production pathway lands as a composite add and a demand change as set/scale ops that reach the time-varying load series, so B1 reads as the (negative) cost of serving it. System design under a whole demand scenario stays the capacity-expansion topic; this card prices the delta of one named intervention.

## Trade-offs

## Limitations

- splitting B1 into producer/consumer surplus per side and congestion rent is manual: read nodal prices and link duals off the solved pair yourself
- benefits are what a deterministic cost-minimising planner sees — no probabilistic adequacy (B6), flexibility (B7) or stability (B8) indicators, and no CBCA/wheeling revenue-allocation layer
- under the binding net-zero cap B2 is ~0 by construction
