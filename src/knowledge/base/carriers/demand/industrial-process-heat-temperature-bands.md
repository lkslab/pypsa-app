---
id: industrial-process-heat-temperature-bands
title: Industrial process heat by temperature band
summary: 'Splitting industrial process-heat demand into temperature levels (low-grade
  <100C, 100-200C steam, 200-500C, >500C furnace heat) so that each band can be supplied
  — and decarbonised — by the technologies physically able to reach it.

  '
when_to_use:
- industrial process heat by temperature
- high-temperature industrial heat
- industrial steam demand
- heat pumps for industry
- electrify industrial heat / electric boilers for factories
- hydrogen for high-temperature furnaces
- which fuels can supply kiln or furnace heat
- temperature bands / temperature levels of industry heat
- decarbonise process heat
- industrial heat demand split
- 'known in pypsa-eur as: gas for industry, coal for industry, solid biomass for industry,
  H2 for industry, industry electricity, low-temperature heat for industry, process
  heat'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST is a bottom-up industry model resolving 60+ products/processes (clinker,
    flat & container glass, primary & secondary aluminium, oxygen & electric steel,
    coke, sinter, paper, ceramics, ammonia, adipic acid, chlorine), each with its
    own heat requirement.
  - Its end-use balance resolves process heating (and cooling) by temperature level,
    following the Rehfeldt et al. bottom-up estimation of heating and cooling demand
    in European industry — the reference for what a full temperature-banded heat balance
    looks like.
  - Process-specific technologies are distinguished from cross-cutting ones (steam
    & hot water systems serve many processes; furnace heat is process-specific), with
    technology data from IPPC BREF studies.
  - More than 10 energy carriers compete to serve each temperature level.
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://irees.de/wp-content/uploads/2020/06/1-031-16_Rehfeldt.pdf
  - https://github.com/fraunhofer-isi/forecast-sites
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:low-temperature
      heat for industry; scripts/build_industry_sector_ratios.py:load_idees_data;
      scripts/build_industry_sector_ratios_intermediate.py:build_industry_sector_ratios_intermediate;
      scripts/build_industrial_energy_demand_per_node.py
  levers:
  - key: industry.sector_ratios_fraction_future
    effect: Per-year interpolation weight between today's country sector ratios and
      future best-in-class (electrified / biomass) ratios — the only way process-heat
      carriers decarbonise.
    default: 0.0 (2020) rising to 1.0 (2050)
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:build_industry_sector_ratios_intermediate
  - key: sector.industry
    effect: Master switch for all industrial loads including the process-heat fuels.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
  boundary:
  - variant: faster or slower exogenous fuel switching of process heat
    rung: L0
    note: industry.sector_ratios_fraction_future per-year values.
  - variant: change which carrier a process is assumed to use in the future (e.g.
      steam to hydrogen instead of biomass)
    rung: L2
    note: edit the per-sector functions in build_industry_sector_ratios.py (iron_and_steel,
      chemicals_industry, nonmetalic_mineral_products, pulp_paper_printing, food_beverages_tobacco,
      non_ferrous_metals, ...).
  - variant: introduce temperature bands with competing supply technologies (heat
      pumps, e-boilers, H2, biomass, gas per band)
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): rule
      build_industry_sector_ratios_endogenous splits the covered sectors'' fuel use
      by the shares of data/industry_heat_temperature_shares.csv (mostly Fleiter et
      al. 2025) into heat100-200 / heat200-500 / heat500+ industry loads per node
      with competing supply links (steam boilers, direct firing, industrial heat pump,
      electric boiler, hydrogen firing; CC twins); today''s intensities, steel excluded,
      sector.industry_heat.exclude_sectors leaves sectors out (default pulp) — see
      industry-process-heat-endogenous'
  - variant: band-endogenise steel process heat
    rung: L5
    note: the bands exclude steel by design, and with sector.endogenous_sectors the
      primary steel heat is inside the route links (BOF coal, DRI reduction agent,
      EAF electricity; [[steel-routes-endogenous]]), so splitting it into bands as
      well would double count; band heat for the exogenous secondary EAF route is
      bespoke.
  - variant: country-specific temperature splits from national data
    rung: L3
    note: the bands exist with EU-wide shares (no country dimension); national splits
      need a country column in data/industry_heat_temperature_shares.csv and its use
      in build_industry_sector_ratios_endogenous.py (L2 code, L3 data).
  where:
  - change: per-carrier industry loads
    anchor: add_industry in prepare_sector_network.py
    provenance: scripts/prepare_sector_network.py:add_industry
  - change: future carrier assumptions per process
    anchor: sector functions in build_industry_sector_ratios.py
    provenance: scripts/build_industry_sector_ratios.py:iron_and_steel; scripts/build_industry_sector_ratios.py:nonmetalic_mineral_products
  - change: exogenous future ratios interpolation
    anchor: rule build_industry_sector_ratios_intermediate
    provenance: scripts/build_industry_sector_ratios_intermediate.py:build_industry_sector_ratios_intermediate;
      rules/build_sector.smk:rule build_industry_sector_ratios_intermediate
  - change: nodal demand per carrier
    anchor: rule build_industrial_energy_demand_per_node
    provenance: scripts/build_industrial_energy_demand_per_node.py; rules/build_sector.smk:rule
      build_industrial_energy_demand_per_node
  data_dependencies:
  - input: JRC-IDEES industry sheets (per-sector fuel and end-use data)
    required_for: sector ratios
    availability: must be built (retrieved); EU-focused — non-EU countries use Eurostat
      fallbacks
  - input: per-process temperature-level data (data/industry_heat_temperature_shares.csv,
      mostly Fleiter et al. 2025)
    required_for: any band-resolved variant
    availability: exists by default (checked into the repo), read only with sector.industry_heat.enable
  demand_dimensions:
    driver: kt/a physical production per sector x MWh/t sector ratios (JRC-IDEES)
      per carrier; no temperature dimension
    spatial: nodal via industrial distribution keys (Hotmaps sites, GEM trackers)
    temporal: flat profile — annual carrier demand / 8760
    scenario: planning_horizons keys in per-year dicts (sector_ratios_fraction_future,
      route fractions)
---

## pypsa-eur

### Approach

By default no temperature bands. Industrial process heat is exogenous fuel demand per sector: the JRC-IDEES sector ratios assign each process to a carrier (gas, coal, solid biomass, hydrogen, electricity, naphtha), and prepare_sector_network.add_industry attaches the summed nodal totals as flat loads ("gas for industry", "coal for industry", "solid biomass for industry", "H2 for industry", "industry electricity"). Only heat below roughly 100C is a heat carrier at all: the "low-temperature heat for industry" load on the urban central / services decentral heat bus. The model never knows what temperature a fuel delivers, so no supply technology competes for a band.

### Mechanism

build_industry_sector_ratios derives future best-in-class MWh/t per carrier and sector (electrifying or biomass-shifting individual processes by assumption); build_industry_sector_ratios_intermediate blends today's country ratios toward them with industry.sector_ratios_fraction_future; build_industrial_energy_demand_per_node multiplies ratios with nodal production; add_industry places one load per carrier and node. Decarbonising process heat therefore happens only through the exogenous ratio trajectory by default; with sector.industry_heat.enable the ratios of rule build_industry_sector_ratios_endogenous replace that chain for the covered sectors in build_industrial_energy_demand_per_node and the optimiser chooses the supply per band.

### Not covered

No band-resolved heat demand, no industrial heat pumps, electric boilers or hydrogen firing as competing supply options, no must-run or storage behaviour of process heat, no per-process temperature data. The industry_heat temperature bands exist (heat100-200 / heat200-500 / heat500+ industry buses with competing supply links) behind sector.industry_heat.enable, off by default — see the industry-process-heat-endogenous carrier card and the industry-heat-endogenous method. With it on, the covered sectors get band-resolved heat demand (today's intensities, mostly Fleiter et al. 2025 shares) and competing supply per band; steel stays exogenous, loads stay flat and there is still no band heat store. With sector.endogenous_sectors as well, steel and cement leave the bands (build_industrial_energy_demand_per_node zeroes them after the band overwrite, so there is no double count): primary steel heat sits inside the route links and the cement kiln draws its heat from its own "cement heat" bus (steel-routes-endogenous, cement-routes-endogenous).
