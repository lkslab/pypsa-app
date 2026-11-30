---
id: electric-boilers
title: Electric boilers
summary: 'Electric (resistive/electrode) boilers producing steam or hot water from
  electricity, replacing fuel-fired boilers in industry and in district/ building
  heating.

  '
when_to_use:
- electric boiler
- e-boiler / electrode boiler
- electric steam generation
- replace gas boilers with electric
- resistive heating
- power-to-heat
- 'pypsa-eur carrier names: urban central resistive heater, rural resistive heater'
- e-boiler
- resistive heating for industry
- power-to-heat in industry
- electrode boiler
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:resistive heater; scripts/prepare_sector_network.py:add_heat;
      scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:low-temperature
      heat for industry; config/config.default.yaml:resistive_heaters
  levers:
  - key: sector.resistive_heaters
    effect: Enable/disable resistive heaters on all heating-system heat buses (serves
      buildings, district heat, and the industrial low-T heat load).
    default: 'true'
    provenance: config/config.default.yaml:resistive_heaters; scripts/prepare_sector_network.py:resistive_heaters
  - key: sector.heating
    effect: Gates add_heat — false removes all heat buses and with them the resistive
      heaters and the industrial low-T heat channel.
    default: 'true'
    provenance: config/config.default.yaml:heating; scripts/prepare_sector_network.py:add_heat
  - key: industry.sector_ratios_fraction_future
    effect: 'The only route to ''electrify industrial steam'': blends today''s fuel-based
      sector intensities towards the future best-available ratios, which move steam
      raising to electricity where JRC-IDEES foresees it; exogenous, no boiler component.'
    default: '{2020: 0.0, 2025: 0.05, 2030: 0.2, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: costs.overwrites
    effect: Override 'central resistive heater' / 'decentral resistive heater' rows
      (investment, efficiency, lifetime).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: electric boilers in district/building heating
    rung: L0
    note: 'default (sector.resistive_heaters: true)'
  - variant: change electric boiler cost/efficiency
    rung: L1
    note: costs.overwrites, or data/custom_costs.csv rows (L3)
  - variant: exogenously electrified industrial steam
    rung: L1
    note: raise industry.sector_ratios_fraction_future — shifts the fixed industry
      loads from gas/biomass towards 'industry electricity' following the JRC-IDEES
      future ratios; no boiler asset, no dispatch
  - variant: industrial electric steam boiler competing for process steam
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): ''<node>
      heat100-200 industry electric boiler'' (cost row ''electric boiler steam'',
      low-voltage bus with the distribution grid) competes with the industrial heat
      pump, gas and biomass steam boilers for the 100-200 °C band — industry-process-heat-endogenous'
  - variant: hybrid gas-electric boiler switching on price
    rung: L0
    note: with sector.industry_heat.enable the gas and electric boilers share the
      band bus and dispatch splits by marginal cost, within the minimum part load
      each newly built plant carries (sector.industry_heat.min_part_load)
  where:
  - change: heating-system resistive heaters
    anchor: scripts/prepare_sector_network.py::add_heat (resistive heater block per
      heat system)
    provenance: scripts/prepare_sector_network.py:add_heat
  - change: industrial loads a steam boiler would have to compete for
    anchor: scripts/prepare_sector_network.py::add_industry (flat 'gas for industry'
      / 'solid biomass for industry' loads)
    provenance: scripts/prepare_sector_network.py:add_industry
  - change: cost rows
    anchor: scripts/process_cost_data.py::prepare_costs / ::overwrite_costs
    provenance: scripts/process_cost_data.py:prepare_costs
  data_dependencies:
  - input: cost rows 'central resistive heater', 'decentral resistive heater'
    required_for: boiler costs and efficiencies
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: heat buses per node (add_heat, district heat share)
    required_for: resistive heater placement and the industrial low-T heat load
    availability: exists by default in sector runs with heating enabled
---

## pypsa-eur

### Approach

Heating side (on by default): with sector.resistive_heaters true, add_heat adds an extendable "{heat_system} resistive heater" Link on every heat bus of every heat system (urban central plus the four decentral systems), costed from the "central resistive heater" / "decentral resistive heater" cost rows, competing against gas boilers, heat pumps, CHP and solar thermal. Because add_industry places the "low-temperature heat for industry" Load on the urban central (or services urban decentral) heat bus, resistive heaters CAN already serve industrial low-temperature heat endogenously. That is the only electric boiler in the model.

### Mechanism

Heating: rule compose_network runs add_heat, resistive heater block gated by options["resistive_heaters"]. Industry: add_industry attaches the per-node industrial energy demand from build_industrial_energy_demand_per_node as flat per-carrier loads ("gas for industry", "solid biomass for industry", "coal for industry", "industry electricity", "H2 for industry", "low-temperature heat for industry"); there is no process-steam bus and no supply-technology choice inside industry.

### Not covered

No industrial process-steam electric boiler: steam raised from gas/biomass inside industry is a fixed fuel load ("gas for industry", "solid biomass for industry") with no electric substitute, and electrification only enters via the exogenous future sector ratios (see the electric-process-heat carrier card). No temperature bands, so no electric option at any process temperature above the district-heating level. The industry_heat temperature bands exist (heat100-200 / heat200-500 / heat500+ industry buses with competing supply links) behind sector.industry_heat.enable, off by default — see the industry-process-heat-endogenous carrier card and the industry-heat-endogenous method. Its electric steam boiler sits in the 100-200 °C band only, on the low-voltage bus with the distribution grid.
