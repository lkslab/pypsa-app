---
id: e-fuels
title: E-fuels
question: 'What does it cost to run ships and aircraft on synthetic fuels — e-methanol,
  e-kerosene, hydrogen — how much synthesis capacity, hydrogen and captured CO2 that
  takes and where it should sit, and when importing the finished fuel beats making
  it: the question shipping lines, airlines, ports, fuel traders and the regulators
  setting fuel mandates ask.'
when_to_use:
- e-fuels for shipping and aviation
- methanol or ammonia or hydrogen ships
- e-kerosene / sustainable aviation fuel cost and build-out
- where should fuel synthesis sit, import or make
- fuel mandates (FuelEU, ReFuelEU) and what they cost the energy system
- green fuel demand and the power it needs
models:
- model: pypsa-eur
  methods:
  - id: fuel-switch-shares
    role: the shipping shares, the aviation factor, the synthesis part loads and the
      import switch — what each key does and that all of them vary per scenario
  - id: co2-budget
    role: the emissions target that makes synthetic fuel compete with fossil; the
      fuel sectors' emissions count against the cap, which is what prices the switch
  - id: h2-network-expansion
    role: where the hydrogen for synthesis comes from — per-node electrolysis, backbone,
      imports — when siting is part of the question
  - id: co2-management
    role: where the CO2 for synthesis comes from and what it competes with (sequestration);
      the second input the siting follows
  - id: pathway-myopic
    role: when the synthesis has to be built — horizons with carry-over for a mandate
      that ramps through the 2030s
  - id: shipping-fuel-endogenous
    role: 'the shipping fuel mix found by the model instead of set: oil, methanol,
      LNG and optionally hydrogen compete per node for one oil-equivalent shipping
      load'
  - id: biogenic-carbon-routes
    role: 'the biogenic-carbon branch of synthesis: e-biomethanol, e-bioSNG and the
      biogas methanol routes switched on next to electrobiofuels, so biomass and biogas
      carbon with hydrogen competes with captured CO2 as the fuel''s carbon source'
  defaults:
  - aspect: fuel-split
    is: 'the shipped shares: shipping on methanol rising from 0.15 in 2030 to 1.0
      in 2050 with oil the remainder and no hydrogen; aviation demand factor 1.0,
      all kerosene'
    note: 'a split is a settled assumption per scenario, never a default to fall into:
      the study names the shares it assumes per horizon for each candidate'
  - aspect: imports-off
    is: sector.imports.enable false — the finished fuel is made domestically unless
      the study turns imports on
    note: an import scenario names the price per carrier and the cap as settled assumptions
  - aspect: shipping-fuel
    is: fixed shares (sector.shipping_endogenous [])
    note: listing fuels replaces their share dicts by an optimised mix; the study
      says which fuels it lists (oil, methanol, lng, hydrogen), the same for every
      horizon
  plots:
  - id: capacity_mix
    role: synthesis, electrolysis and capture capacity per scenario
  - id: compare_system_cost
    role: candidate fuel splits and make-vs-import on system cost
  - id: region_map
    role: where synthesis sits — Fischer-Tropsch and methanolisation capacity per
      cluster
  - id: energy_balance
    role: 'today''s final energy use by carrier: the oil and gas e-fuels would replace'
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
---

## pypsa-eur

### Approach

pypsa-eur by default takes the fuel split as an input and optimises the synthesis and its siting: scripts/prepare_sector_network.py:add_shipping splits the shipping demand by the methanol, hydrogen, oil and LNG shares per horizon (or, with sector.shipping_endogenous and the method shipping-fuel-endogenous, lets the model choose the shipping fuel per node among the listed fuels: oil, methanol, LNG through CH4 liquefaction with its methane slip counted as CO2-equivalent, and hydrogen when listed, which makes shipping hydrogen an endogenous hydrogen demand), scripts/prepare_sector_network.py:add_aviation adds the kerosene load (scaled by sector.aviation_demand_factor, met from the oil balance or from methanol-to-kerosene), and the synthesis routes — Fischer-Tropsch and methanolisation Links per cluster with minimum part loads, fed by hydrogen and captured CO2 — compete with fossil fuel under the emissions cap and with imports at a configured price. Beside them runs a biogenic-carbon branch: hydrogen-boosted biomass routes that put the carbon a gasifier would vent into the fuel instead of drawing CO2 from capture — electrobiofuels (to oil, on by default) and, with the biogenic-carbon-routes method, e-biomethanol, e-bioSNG and the biogas methanol routes (biogas to methanol, e-biogas-methanol) — next to the unboosted BtL and biomass-to-methanol. The fuel-switch-shares method settles the share and synthesis keys, all per-scenario, so a "which fuel" question is a scenario set, one per split, compared on system cost, or one run with the shipping split found by shipping-fuel-endogenous; sector.methanol.meoh_to_oa adds methanol-to-olefins/aromatics as a further methanol offtake; the siting falls out of hydrogen and CO2 availability per cluster. The target comes from co2-budget, the hydrogen supply from h2-network-expansion and the CO2 supply from co2-management when those are part of the question, the timing from pathway-myopic. The carrier cards shipping-demand, aviation-demand, e-methanol, e-kerosene-saf, e-diesel-fischer-tropsch, methanol-ships, green-ammonia, advanced-biofuels and biomass-to-methanol carry the levers. Results are read off the fuel loads per cluster, the synthesis Links (capacity, dispatch, where) and the import Generators.

### Trade-offs

- the shipping split priced or found: with the shares the study spends its scenarios on candidate splits (methanol ships vs hydrogen ships vs oil-with-offsets) rather than on resolution; with sector.shipping_endogenous the model finds the split in one run, but with no vessel or engine costs and only the CO2 cap to bound it, so the found mix is a fuel-cost answer, and the LNG engine efficiency is a placeholder. Aviation stays priced either way (SAF via FT vs via methanol)
- synthesis siting follows hydrogen and CO2 — a siting answer needs the backbone and the CO2 network in scope, which widens the run; a cost answer does not
- import vs domestic is a price assumption (sector.imports.price) the model cannot test, so the robust study runs the price as a scenario dimension
- the carbon source of the fuel — biogenic carbon with hydrogen (the boosted routes), captured CO2 (point source or DAC through co2 stored) or fossil with removals elsewhere — is decided by the CO2 cap, the biomass potential and the sequestration potential together, so a study that wants this answer turns on biogenic-carbon-routes and spends its scenarios on biomass availability and storage potential rather than on resolution; with ample storage the biomass carbon tends to be stored and the fuel made from captured CO2

### Limitations

- ammonia as a shipping fuel is neither a shipping share nor on the endogenous shipping menu at this anchor (the ammonia chain exists for industry), and aviation has no route split — kerosene, synthetic or fossil, decided by the oil balance; hydrogen aircraft do not exist in the model
- shipping and aviation demand is national, attributed to clusters by port and population, never a route or an airport; the four shipping shares only warn when they do not sum to one
- Fischer-Tropsch and methanolisation are added inside add_industry, so sector.industry must stay true — a scope that drops industry drops the synthesis routes
- fuel mandates are not constraints the model enforces: a mandate becomes the share dict the study assumes, and the cost of the mandate is the system-cost difference against the unmandated split
- no fuel-origin quota: hydrogen is any H2 on the nodal bus and liquids pool on one oil bus, so the model neither tracks electrolytic (RFNBO) origin nor enforces a ReFuelEU aviation or FuelEU maritime sub-quota; an e-biofuel route counts as whatever the study's own accounting says
