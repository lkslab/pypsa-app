---
id: mechanical-vapour-recompression
title: Mechanical vapour recompression
summary: 'Mechanical vapour recompression (MVR) — electrically recompressing waste
  vapour to reuse it as process steam, drastically cutting boiler fuel in evaporation,
  distillation and drying (food, paper, chemicals).

  '
when_to_use:
- mechanical vapour recompression
- MVR
- vapor recompression
- steam recompression
- reuse process vapour
- efficient evaporation / drying
- cut steam demand in food or paper industry
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_industry; scripts/build_industry_sector_ratios.py:food_beverages_tobacco;
      scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future;
      scripts/build_industrial_energy_demand_per_node.py
  levers:
  - key: industry.sector_ratios_fraction_future
    effect: Pace of the exogenous shift from today's fuel-based sector intensities
      to the future ratios — the only config-level handle on industrial steam fuel
      use.
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: sector.industry
    effect: Master switch for industry demand (the loads MVR would reduce).
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
  boundary:
  - variant: exogenous MVR savings (reduced fuel, added electricity)
    rung: L2
    note: no config hook — adjust the affected sector functions in build_industry_sector_ratios.py
      (food_beverages_tobacco, pulp_paper_printing) or post-process industry_sector_ratios_{year}.csv
      (L3)
  - variant: electric steam upgrading competing against fuel boilers (MVR-adjacent)
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): the
      heat100-200 industry bus per node with the industrial heat pump and the electric
      steam boiler competing against gas and biomass steam boilers — industry-process-heat-endogenous'
  - variant: MVR as a distinct technology in that steam band
    rung: L2
    note: 'on top of the band: an MVR entry in the supply dict of add_industry_heat
      plus the allowed technologies literal of sector.industry_heat in the config
      validation; needs an MVR cost row (L3 — none exists in technology-data, supply
      via data/custom_costs.csv)'
  - variant: cap MVR to the evaporation/drying share of a sector's steam
    rung: L4
    note: requires an applicability split of steam demand per sector — data plus the
      demand-rule code
  - variant: true vapour-stream model (recompression of a process's own output vapour)
    rung: L5
    note: needs process-level mass/heat flows that do not exist in any PyPSA-Eur structure
  where:
  - change: exogenous fuel/electricity rebalancing per sector
    anchor: scripts/build_industry_sector_ratios.py sector functions (food_beverages_tobacco,
      pulp_paper_printing)
    provenance: scripts/build_industry_sector_ratios.py:food_beverages_tobacco; scripts/build_industry_sector_ratios.py:pulp_paper_printing
  - change: where a steam bus and MVR link would be added
    anchor: scripts/prepare_sector_network.py::add_industry (flat fuel loads; add_EVs
      is the device-bus + Link template)
    provenance: scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:add_EVs
  - change: custom MVR cost row
    anchor: data/custom_costs.csv (costs.custom_cost_fn) consumed by process_cost_data
    provenance: config/config.default.yaml:custom_cost_fn; scripts/process_cost_data.py:prepare_costs
  data_dependencies:
  - input: MVR cost and COP data (investment, recompression COP, applicability shares)
    required_for: a dedicated MVR technology
    availability: absent — must be sourced (e.g. DEA industrial process heat catalogue)
  - input: process-steam share of each sector's fuel demand
    required_for: any explicit steam representation
    availability: absent from the workflow (JRC-IDEES carries fuel totals per sector,
      not steam)
---

## pypsa-eur

### Approach

Nothing MVR-specific — no MVR component, cost row or config key exists anywhere in the workflow, and industrial process steam is not a modelled quantity: the steam raised in the MVR-relevant industries (food, beverages and tobacco; pulp/paper; chemicals; textiles) is indistinguishable inside the flat "gas for industry" / "solid biomass for industry" / "low-temperature heat for industry" loads built by the demand chain (build_industry_sector_ratios -> build_industrial_energy_demand_per_node) and attached in add_industry. The only electrification path is exogenous: the future best-available sector ratios blended in by industry.sector_ratios_fraction_future.

### Mechanism

rule build_industry_sector_ratios (per-sector fuel/electricity intensities from JRC-IDEES) -> build_industry_sector_ratios_intermediate (today/future blend) -> build_industrial_energy_demand_per_node -> prepare_sector_network::add_industry (rule compose_network) attaches flat per-carrier loads; no steam bus, no supply technology inside industry.

### Not covered

No vapour stream or recompression technology; no explicit steam demand, temperature bands or supply competition inside industry; no representation of avoided-steam efficiency investments; no process-level heat integration or cascading. MVR can only be represented by shrinking fuel rows and adding electricity in the sector-ratio machinery (code/data edit, no config hook), or through the industry_heat bands (sector.industry_heat.enable, off by default): the 100-200 °C band bus with its industrial heat pump is the MVR-adjacent proxy, see industry-process-heat-endogenous.
