---
out_of_box:
  provenance: scripts/build_daily_heat_demand.py:cutout.heat_demand; scripts/build_industry_sector_ratios.py:Process
    cooling; scripts/build_transport_demand.py:cooling; config/config.default.yaml:heat_source_cooling
levers: []
boundary:
- variant: Today's AC electricity implicitly in the load
  rung: L0
  note: Historical ENTSO-E/OPSD profiles include actual cooling consumption; not separable.
- variant: Weather-driven cooling demand time series
  rung: L4
  note: New rule mirroring build_daily_heat_demand/build_hourly_heat_demand (atlite
    exposes cooling_demand in recent versions); wildcard/output plumbing in rules/build_sector.smk.
- variant: Explicit cooling load with totals
  rung: L5
  note: Cooling totals would need extraction from JRC-IDEES residential/tertiary data
    (not currently read) or Odyssee — L3 data — plus load construction and base-load
    subtraction in prepare_sector_network.
- variant: District cooling
  rung: L5
  note: No carrier/bus structure; district heating in add_heat is the closest pattern.
where:
- change: Template for a cooling rule
  anchor: rule build_daily_heat_demand -> scripts/build_daily_heat_demand.py
  provenance: rules/build_sector.smk:build_daily_heat_demand
- change: Where industrial process cooling already lives
  anchor: scripts/build_industry_sector_ratios.py ('Process cooling' keys)
  provenance: scripts/build_industry_sector_ratios.py:Process cooling
- change: Template for load construction and subtraction
  anchor: scripts/prepare_sector_network.py:build_heat_demand (electric-heat subtraction
    pattern)
  provenance: scripts/prepare_sector_network.py:build_heat_demand
data_dependencies:
- input: Cooling totals per country
  required_for: Explicit cooling load
  availability: absent from the extracted energy totals (JRC parsing reads no cooling
    rows)
- input: Weather cutout
  required_for: CDD shape
  availability: exists by default
demand_dimensions:
  driver: None for buildings; industrial process cooling embedded in JRC industry
    sector ratios
  spatial: None; population layouts would be the natural key
  temporal: None; CDD via atlite would be the natural shape
  scenario: None
---

## Approach

NO building space-cooling end-use — grounded absence for buildings. Cooling appears in the repo only as: (1) industrial process cooling, parsed from JRC-IDEES industry sheets ('Process cooling' subsectors, e.g. Chemicals and Food) into electricity demand inside the industry sector ratios — embedded in 'industry electricity', not weather-driven; (2) vehicle cabin heating/cooling corrections in build_transport_demand; (3) a district-heating heat-source parameter named heat_source_cooling in the config. Residential/services air conditioning is implicitly inside the historical base electricity load and is neither identified nor scalable. The heating pipeline (build_daily_heat_demand) is HDD-only.

## Mechanism

None for buildings. Industrial process cooling: rule-chain around build_industry_sector_ratios folds JRC 'Process cooling' electricity into industry demand.

## Not covered

Cooling degree-day time series, AC loads, district cooling, reversible heat pumps, cooling in the JRC residential/tertiary extraction (build_energy_totals reads space heating, water heating and cooking — no cooling rows).
