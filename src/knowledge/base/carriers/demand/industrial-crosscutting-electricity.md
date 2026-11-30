---
id: industrial-crosscutting-electricity
title: Industrial cross-cutting electricity (motors, compressed air, lighting)
summary: 'The electricity used by cross-cutting technologies present in every factory
  — electric motor systems, pumps and fans, compressed air, lighting — as opposed
  to process-specific electricity (electrolysis, arc furnaces), each with its own
  efficiency-improvement potential.

  '
when_to_use:
- electric motor efficiency in industry
- compressed air demand / leakage savings
- industrial lighting electricity
- cross-cutting technologies
- motor systems / variable speed drives
- split industry electricity by end-use
- pumps and fans electricity
- industrial electricity demand breakdown
- 'known in pypsa-eur as: industry electricity, industry new electricity'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST distinguishes process-specific from CROSS-CUTTING technologies — electric
    motors, steam & hot water systems, space heating, lighting — with technology data
    drawn from IPPC BREF studies.
  - Cross-cutting electricity carries its own energy-efficiency measures (EEMs) with
    explicit technology diffusion and stock turnover, separate from process-route
    changes.
  - The bottom-up structure (60+ products/processes) lets cross-cutting demand scale
    with activity in each sector while EEMs bend the intensity.
  - More than 10 energy carriers are tracked, so motor electrification vs steam-system
    fuel choices are separable.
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
    provenance: scripts/build_industry_sector_ratios.py:Air compressors; scripts/build_industry_sector_ratios.py:Motor
      drives; scripts/build_industry_sector_ratios.py:Lighting; scripts/prepare_sector_network.py:industry
      electricity
  levers:
  - key: sector.industry
    effect: On/off for the industry block.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
  - key: industry.sector_ratios_fraction_future
    effect: Interpolates toward best-in-class ratios — the only built-in intensity-reduction
      lever covering cross-cutting electricity.
    default: 0.0 (2020) rising to 1.0 (2050)
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: industry.temporal_electricity_industry_load
    effect: true shapes the industry electricity load (cross-cutting uses included)
      with hourly FfE branch profiles weighted by the node's sector mix instead of
      annual / nhours.
    default: 'false'
    provenance: config/config.default.yaml:temporal_electricity_industry_load; scripts/prepare_sector_network.py:temporal_electricity_industry_load
  boundary:
  - variant: hourly (weekday, shift, holiday) shape on industry electricity
    rung: L0
    note: 'industry.temporal_electricity_industry_load: true (method [[industry-load-profiles]]):
      FfE open data id 59, German 2017 branch profiles weighted by the node''s JRC-IDEES
      sector electricity mix and projected to every country; one shape per branch,
      no plant-level flexibility'
  - variant: scale cross-cutting electricity intensity (e.g. 25% motor-system savings)
    rung: L2
    note: multiply the sel = [Lighting, Air compressors, Motor drives, Fans and pumps]
      contributions in build_industry_sector_ratios by a factor — the rows are already
      isolated per sector.
  - variant: carry cross-cutting electricity as its own carrier column
    rung: L3
    note: add an index entry in build_industry_sector_ratios and keep the sel sum
      separate from elec; plumb the new column through build_industrial_energy_demand_per_node.
  - variant: separate network loads for motors / lighting etc.
    rung: L4
    note: new columns in build_industrial_energy_demand_per_node + Load blocks in
      add_industry.
  - variant: endogenous motor-efficiency choice (invest in drives vs buy electricity)
    rung: L5
    note: demand-side efficiency investment components do not exist in the industry
      block; bespoke Python.
  where:
  - change: cross-cutting end-use summation per sector
    anchor: sel list in each sector function of build_industry_sector_ratios (iron_and_steel,
      chemicals_industry, food_beverages_tobacco, ...)
    provenance: scripts/build_industry_sector_ratios.py:Air compressors; scripts/build_industry_sector_ratios.py:iron_and_steel
  - change: column plumbing
    anchor: rule build_industrial_energy_demand_per_node
    provenance: rules/build_sector.smk:rule build_industrial_energy_demand_per_node;
      scripts/build_industrial_energy_demand_per_node.py:rename_sectors
  - change: network loads and base-load deduction
    anchor: add_industry in prepare_sector_network (industry electricity load; current
      electricity deduction)
    provenance: scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:current
      electricity
  data_dependencies:
  - input: JRC-IDEES end-use sheets (Lighting / Air compressors / Motor drives / Fans
      and pumps rows)
    required_for: any cross-cutting split or scaling
    availability: must be built (retrieved); EU-focused
  - input: motor-system efficiency measure data (savings, costs) if endogenising
    required_for: L5 endogenous efficiency
    availability: absent
  demand_dimensions:
    driver: kt/a production x MWh/t ratios whose elec term includes the four cross-cutting
      JRC-IDEES end-uses
    spatial: Hotmaps/GEM distribution keys per sector
    temporal: flat annual/nhours constant p_set by default; hourly FfE branch profile
      with industry.temporal_electricity_industry_load
    scenario: sector_ratios_fraction_future per planning horizon; production scenarios
---

## pypsa-eur

### Approach

Not covered as a distinct category in the network — but the derivation is end-use aware: in build_industry_sector_ratios every sector function explicitly sums the JRC-IDEES rows "Lighting", "Air compressors", "Motor drives" and "Fans and pumps" (sel list) into the sector's "elec" intensity, alongside electrified process end-uses. The network then sees only the aggregate "industry electricity" load, flat by default and hourly with industry.temporal_electricity_industry_load.

### Mechanism

Per-sector MWh/t ratios x kt/a nodal production (build_industrial_energy_demand_per_node) become the "industry electricity" Load in prepare_sector_network.add_industry; today's industrial electricity is simultaneously deducted from the base electricity load profile via the "current electricity" column.

### Not covered

No separate motors/compressed-air/lighting loads, no EEM or motor-class (IE3/IE4) representation, no endogenous trade-off between paying for efficient drives and buying electricity.
