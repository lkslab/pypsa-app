---
id: district-heating-demand-share
title: District heating share of heat demand (demand-side allocation)
summary: 'What fraction of building heat demand is served by centralised district
  heating networks (urban central) versus individual decentral heating — the demand-side
  split that decides how much heat load lands on urban central heat buses.

  '
when_to_use:
- change the district heating share
- expand district heating
- how much heat is supplied by heat networks
- urban central heat demand allocation
- model a city with a district heating system
- no district heating in my country — turn it off
- increase DH penetration by 2050
- district heating rollout scenario
- heat network losses
- split heat demand between central and decentral
- communal heating / centralized heating share
- 'known in pypsa-eur as: central heat, urban central heat'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_district_heat_share.py:dist_fraction_node; scripts/build_energy_totals.py:build_district_heat_share;
      scripts/prepare_sector_network.py:district fraction of node; scripts/definitions/heat_system.py:heat_demand_weighting;
      rules/build_sector.smk:build_district_heat_share
  levers:
  - key: sector.district_heating.potential
    effect: 'Ceiling on urban heat demand servable by DH; scalar or per-country dict
      (missing countries take the ''default'' entry, which is then required).

      '
    default: '0.6'
    provenance: config/config.default.yaml:district_heating; scripts/build_district_heat_share.py:central_fraction
  - key: sector.district_heating.progress
    effect: 'Per-investment-year dict interpolating from today''s data-derived share
      (0) to the potential ceiling (1).

      '
    default: '{2020: 0.0, 2025: 0.1, 2030: 0.25, 2035: 0.4, 2040: 0.55, 2045: 0.75,
      2050: 1.0}'
    provenance: config/config.default.yaml:district_heating; scripts/build_district_heat_share.py:progress
  - key: sector.district_heating.district_heating_loss
    effect: Urban central heat load multiplied by (1 + district_heating_loss).
    default: '0.15'
    provenance: config/config.default.yaml:district_heating_loss; scripts/prepare_sector_network.py:district_heating_loss
  - key: energy.energy_totals_year
    effect: Which historical year's country DH share column is read from the energy-totals-derived
      district_heat_share.csv resource.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year; scripts/build_district_heat_share.py:energy_totals_year;
      rules/build_sector.smk:energy_totals_year
  boundary:
  - variant: turn district heating expansion off
    rung: L0
    note: 'sector.district_heating.progress: 0 for all years (there is no wildcard
      shortcut any more)'
  - variant: raise/lower DH penetration trajectory
    rung: L0
    note: edit sector.district_heating.progress per-year dict + potential
  - variant: different DH ceiling per country
    rung: L1
    note: 'sector.district_heating.potential as a {country: value, default: value}
      dict — natively supported in build_district_heat_share.py'
  - variant: override historical DH share for a country
    rung: L3
    note: edit data/district_heat_share.csv ('share to satisfy heat demand (residential)
      in percent'); note build_energy_totals takes the MINIMUM of this and JRC IDEES,
      so raising a share above IDEES needs the L2 edit in build_district_heat_share
      (function in build_energy_totals.py)
  - variant: per-node / city-level DH shares from own data
    rung: L3
    note: replace or post-process the district_heat_share_{horizon}.csv resource (columns
      'district fraction of node', 'urban fraction')
  - variant: change the nodal allocation formula
    rung: L2
    note: edit scripts/build_district_heat_share.py (dist_fraction_node arithmetic)
      — isolated script, no network side effects
  - variant: change the central/decentral demand weighting itself
    rung: L2
    note: HeatSystem.heat_demand_weighting in scripts/definitions/heat_system.py
  - variant: DH demand share driven by mapped DH-area polygons
    rung: L4
    note: dh_areas geodata (rule build_dh_areas from retrieve_dh_areas) currently
      scopes DH heat sources, not the demand split; wiring it into the share needs
      new rule plumbing into build_district_heat_share
  where:
  - change: nodal DH share, per-country potential dict, progress application
    anchor: scripts/build_district_heat_share.py (rule build_district_heat_share)
    provenance: scripts/build_district_heat_share.py:dist_fraction_node; rules/build_sector.smk:build_district_heat_share
  - change: historical country share derivation (IDEES + csv minimum)
    anchor: scripts/build_energy_totals.py:build_district_heat_share
    provenance: scripts/build_energy_totals.py:build_district_heat_share
  - change: heat load weighting per heat system and loss markup
    anchor: scripts/prepare_sector_network.py:add_heat + scripts/definitions/heat_system.py:heat_demand_weighting
    provenance: scripts/prepare_sector_network.py:add_heat; scripts/definitions/heat_system.py:heat_demand_weighting
  - change: DH area polygons (heat-source scoping, adjacent to this card)
    anchor: rule build_dh_areas / rule retrieve_dh_areas
    provenance: rules/build_sector.smk:build_dh_areas; rules/retrieve.smk:retrieve_dh_areas
  data_dependencies:
  - input: JRC IDEES + data/district_heat_share.csv
    required_for: historical country DH shares
    availability: exists by default (IDEES retrieved; csv ships with repo, EU-focused
      country list)
  - input: clustered pop_layout (urban/rural per node)
    required_for: nodal allocation
    availability: must be built
  - input: dh_areas.gpkg (retrieve_dh_areas)
    required_for: DH-area-constrained heat sources (adjacent, not the demand share
      itself)
    availability: retrieved from archive by default
  demand_dimensions:
    driver: country residential/services heat totals (eurostat/IDEES); DH share =
      min(IDEES, data csv) for energy_totals_year, expanded by potential x progress
    spatial: nodal via urban population fractions in build_district_heat_share.py;
      urban central buses only where dist_fraction > 0
    temporal: hourly heat demand profiles weighted by time-constant dist/urban fractions;
      urban central carries the 1.15 loss markup
    scenario: progress and (optionally per-country) potential resolved per planning_horizons
---

## pypsa-eur

### Approach

Data-driven historical country DH shares plus a config-driven expansion path. build_energy_totals.py (function build_district_heat_share) derives district heat share per country and year from JRC IDEES, filling gaps from data/district_heat_share.csv and conservatively taking the minimum of both. Rule build_district_heat_share (scripts/build_district_heat_share.py) makes the share nodal via urban population, supports a per-country potential dict (with required 'default' fallback), and applies progress x (urban_fraction x potential - today's share), clipped at zero, writing 'district fraction of node' and 'urban fraction' per node. add_heat in prepare_sector_network.py reads that file and weights heat loads per HeatSystem (heat_demand_weighting: urban central = dist_fraction; urban decentral = urban_fraction - dist_fraction; rural = 1 - urban_fraction); urban central load is scaled by (1 + district_heating_loss).

### Mechanism

Loads with carrier "<heat system> heat" created in scripts/prepare_sector_network.py:add_heat from the district_heat_share_{horizon}.csv resource; urban central buses only exist where dist_fraction > 0.

### Not covered

Shares are country-level made nodal by urban population — no city-level DH network data drives the demand split (the dh_areas geodata constrains DH heat sources, not the demand share); the loss markup is a flat multiplier.
