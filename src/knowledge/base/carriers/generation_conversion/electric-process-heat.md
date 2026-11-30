---
id: electric-process-heat
title: Electric industrial process heat
summary: 'Direct electrification of industrial process heat — furnaces, kilns, dryers
  and steam — replacing gas, coal, oil or biomass firing with electricity.

  '
when_to_use:
- electrify industry
- electric process heat
- industrial electrification
- switch industry from gas to electricity
- electric furnaces and kilns
- fuel switching in industry
- industry electricity demand growth
- 'pypsa-eur terms: industry electricity, sector_ratios_fraction_future'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industry_sector_ratios.py:chemicals_industry; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future;
      scripts/prepare_sector_network.py:industry electricity; scripts/prepare_sector_network.py:add_industry;
      scripts/build_industrial_energy_demand_per_node.py
  levers:
  - key: industry.sector_ratios_fraction_future
    effect: 'Pace of the exogenous electrification pathway: 0 keeps today''s country
      fuel mixes, 1 applies the fully electrified best-in-class ratios.'
    default: '{2020: 0.0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85,
      2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: sector.industry
    effect: Master switch for all industry demand.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
  boundary:
  - variant: faster/slower exogenous industrial electrification
    rung: L1
    note: reshape industry.sector_ratios_fraction_future (per horizon)
  - variant: change a specific sector's electric intensity in the exogenous path
    rung: L2
    note: edit the sector function in build_industry_sector_ratios.py (e.g. chemicals_industry,
      nonmetalic_mineral_products) — no config hook
  - variant: endogenous electric vs fuel competition for process heat
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): band
      loads per node with an industrial heat pump and an electric steam boiler (both
      on the low-voltage bus with the distribution grid) competing with gas and biomass
      boilers at 100-200 °C; no electric option above 200 °C; today''s intensities
      for the covered sectors — industry-process-heat-endogenous'
  - variant: direct electric furnace/kiln above 200 °C as a network component
    rung: L4
    note: same prerequisite; no cost row exists for high-T electric heat either (L3
      data part)
  - variant: time-flexible electrified process heat (load shifting)
    rung: L5
    note: industry loads are flat Loads; demand-side shifting needs a Link+Store structure
      per node (bespoke)
  where:
  - change: future electrified intensities per sector
    anchor: scripts/build_industry_sector_ratios.py sector functions (iron_and_steel,
      chemicals_industry, nonmetalic_mineral_products, non_ferrous_metals, pulp_paper_printing)
    provenance: scripts/build_industry_sector_ratios.py:nonmetalic_mineral_products;
      scripts/build_industry_sector_ratios.py:non_ferrous_metals
  - change: today-to-future blending
    anchor: scripts/build_industry_sector_ratios_intermediate.py::build_industry_sector_ratios_intermediate
    provenance: scripts/build_industry_sector_ratios_intermediate.py:build_industry_sector_ratios_intermediate
  - change: industry electricity load attachment and base-load rescaling
    anchor: scripts/prepare_sector_network.py::add_industry ('industry electricity',
      'current electricity')
    provenance: scripts/prepare_sector_network.py:current electricity
  data_dependencies:
  - input: JRC-IDEES industry sheets (fec/ued/emi per sector)
    required_for: both today's mixes and the electrified future ratios
    availability: retrieved by the workflow (rule retrieve_jrc_idees)
---

## pypsa-eur

### Approach

One mechanism, exogenous and on by default: deep electrification is BAKED INTO the future sector ratios of build_industry_sector_ratios — steel furnaces/refining/rolling and product finishing "assume fully electrified", chemicals furnaces and process cooling fully electrified, ceramics "Everything is electrified" (microwave drying/sintering, electric kilns), glass electric melting tanks, aluminium fully electric secondary route, etc. Each country's intensity is blended from today's JRC-IDEES values towards these electrified ratios by industry.sector_ratios_fraction_future (default 0 in 2020 -> 1.0 in 2050), so industry electricity demand grows along the pathway and lands as the flat "industry electricity" Load per node in add_industry (today's industrial electricity is first subtracted from the base load via the "current electricity" column).

### Mechanism

rule build_industry_sector_ratios -> build_industry_sector_ratios_intermediate (fraction_future blend) -> build_industrial_energy_demand_per_node -> add_industry loads ("industry electricity", "gas for industry", "solid biomass for industry", "coal for industry", "H2 for industry", "low-temperature heat for industry"), all attached in rule compose_network.

### Not covered

No endogenous fuel switching by default: the model cannot trade a gas-for-industry MWh against an industry-electricity MWh, and there is no electric furnace, kiln, boiler or heat-pump component inside industry at any process temperature (the only electric heat supply that reaches industry is via the "low-temperature heat for industry" load on district-heating buses, where resistive heaters and heat pumps compete). No temperature bands. All industry loads are flat (annual/8760). The industry_heat temperature bands exist (heat100-200 / heat200-500 / heat500+ industry buses with competing supply links) behind sector.industry_heat.enable, off by default — see the industry-process-heat-endogenous carrier card and the industry-heat-endogenous method. Even then there is no electric option above 200 °C, and the covered sectors run on today's intensities rather than the electrified future ratios.
