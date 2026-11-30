---
id: industrial-heat-pumps
title: Industrial heat pumps
summary: 'High-temperature heat pumps supplying industrial process heat and steam,
  displacing fuel-fired boilers with efficient electricity use at low and medium temperatures.

  '
when_to_use:
- industrial heat pump
- high temperature heat pump
- heat pumps for process heat / steam
- electrify industrial steam
- power-to-heat in industry
- COP for industrial heat
- industrial heat pumps
- heat pump for process heat
- electrify industrial heat with heat pumps
- replace industrial gas boilers with heat pumps
- industry low temperature heat
- COP for industry heat
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:low-temperature heat for industry;
      scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:heat_pump_sources;
      rules/build_sector.smk:build_cop_profiles; scripts/build_industrial_energy_demand_per_node.py
  levers:
  - key: sector.heat_pump_sources
    effect: Which heat-pump sources exist per heat system (air, ground, and for urban
      central also river/sea/geothermal etc.) — these are the only heat pumps that
      can serve the industrial low-T heat load.
    default: '{urban central: [air], urban decentral: [air], rural: [air, ground]}'
    provenance: config/config.default.yaml:heat_pump_sources; scripts/prepare_sector_network.py:heat_pump_sources
  - key: sector.industry
    effect: Master switch for all industry demand, including the low-temperature heat
      load.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
  - key: industry.sector_ratios_fraction_future
    effect: Exogenous pathway that shifts sector intensities towards electrified best-available
      ratios — the only lever moving industrial heat away from fuels.
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  boundary:
  - variant: heat pumps serving industrial low-temperature heat via district heating
    rung: L0
    note: default — emergent dispatch of the heat-bus heat pumps against the 'low-temperature
      heat for industry' load
  - variant: exogenously electrified industrial heat
    rung: L1
    note: raise industry.sector_ratios_fraction_future; no heat pump asset, demand
      simply moves to 'industry electricity'
  - variant: dedicated industrial heat pump for 100-200 °C process heat/steam
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous) adds
      ''<node> heat100-200 industry heat pump'' per node (cost row ''industrial heat
      pump high temperature'', fixed COP, low-voltage bus with the distribution grid,
      free source heat) competing with the electric steam boiler, gas and biomass
      boilers in the 100-200 °C band — industry-process-heat-endogenous'
  - variant: temperature-dependent industrial COP time series
    rung: L5
    note: the build_cop_profiles chain is keyed to heat systems and sources, not industrial
      processes; a dynamic industrial COP is bespoke on top of the L4 variant
  - variant: waste-heat-source industrial heat pumps
    rung: L5
    note: no industrial waste-heat source exists to draw from (see waste-heat-recovery
      carrier card)
  where:
  - change: industrial low-temperature heat load placement
    anchor: scripts/prepare_sector_network.py::add_industry ('low-temperature heat
      for industry' Load)
    provenance: scripts/prepare_sector_network.py:low-temperature heat for industry
  - change: heat-bus heat pumps that can serve it
    anchor: scripts/prepare_sector_network.py::add_heat (heat_pump_sources loop)
    provenance: scripts/prepare_sector_network.py:add_heat
  - change: heat pump COP profiles
    anchor: rule build_cop_profiles (scripts/build_cop_profiles/)
    provenance: rules/build_sector.smk:build_cop_profiles
  - change: heat pump cost row processing
    anchor: scripts/process_cost_data.py::prepare_costs / ::overwrite_costs
    provenance: scripts/process_cost_data.py:prepare_costs
  data_dependencies:
  - input: cost rows for the heat-system heat pumps (looked up per system and source
      via heat_system.heat_pump_costs_name)
    required_for: the heat pumps that serve the industrial low-T heat load
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: JRC-IDEES industrial energy demand + production today
    required_for: today's sector intensities, including the low-temperature heat share
    availability: must be built (rules build_industrial_energy_demand_per_country_today,
      build_industrial_production_per_country)
---

## pypsa-eur

### Approach

Indirect only. Industrial low-temperature heat demand is attached in add_industry as a "low-temperature heat for industry" Load on the urban central (or services urban decentral) heat bus, where the district-heating / decentral heat pumps added in add_heat (one "{heat_system} {source} heat pump" Link per configured sector.heat_pump_sources entry, COP time series from rule build_cop_profiles) compete with gas boilers, resistive heaters, CHP and solar thermal to serve it — so heat-pump-served industrial low-T heat exists out of the box, just not as a dedicated industrial technology. There is no industrial heat pump component: industrial process heat and steam above the district-heating level are flat fuel loads ("gas for industry", "solid biomass for industry", "coal for industry", "H2 for industry") with no electric substitute.

### Mechanism

rule build_industry_sector_ratios -> build_industrial_energy_demand_per_node (per-carrier industrial demand, its "low-temperature heat" column routed to heat buses) -> prepare_sector_network::add_industry (in rule compose_network) attaches the loads; add_heat builds the heat-bus heat pumps whose dispatch may cover the industrial low-T share.

### Not covered

By default no industrial (high-temperature) heat pump at any process temperature — no "industrial heat pump high temperature" link, no temperature bands, no supply competition inside industry. The industry_heat temperature bands exist (heat100-200 / heat200-500 / heat500+ industry buses with competing supply links) behind sector.industry_heat.enable, off by default — see the industry-process-heat-endogenous carrier card and the industry-heat-endogenous method. Its heat pump (100-200 °C band only) runs at the catalogue COP with free, unlimited source heat (excess heat assumed), draws electricity from the node (the low-voltage bus with the distribution grid) and has no waste-heat source or temperature lift.
