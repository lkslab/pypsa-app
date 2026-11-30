---
id: floating-solar
title: Floating solar
summary: 'Photovoltaic arrays floated on water bodies (reservoirs, lakes, near-shore
  sea), often colocated with hydropower dams.

  '
when_to_use:
- add floating solar / floatovoltaics
- solar panels on reservoirs or lakes
- FPV
- solar on hydropower dams
- offshore / marine solar
- land is scarce, put solar on water
- 'pypsa-eur: no floating-solar carrier exists; nearest terms: solar, solar-hsat (land
  PV), offwind-float (floating WIND, unrelated)'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: config/config.default.yaml:corine; rules/build_electricity.smk:determine_availability_matrix;
      scripts/determine_availability_matrix.py:grid_codes; scripts/add_electricity.py:attach_wind_and_solar;
      scripts/process_cost_data.py:overwrite_costs
  levers:
  - key: renewable.solar.corine
    effect: 'Crude proxy only: appending CORINE water-body classes lets ordinary ''solar''
      be sited on inland water at land-PV cost — no distinct carrier, no floating
      capex.'
    default: '[1..20, 26, 31, 32]'
    provenance: config/config.default.yaml:corine; scripts/determine_availability_matrix.py:grid_codes
  - key: electricity.renewable_carriers
    effect: Where any new floating-solar carrier must be registered.
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, hydro]'
    provenance: config/config.default.yaml:renewable_carriers; rules/build_electricity.smk:input_profile_tech
  - key: costs.custom_cost_fn
    effect: The hook for supplying a floating-PV costs row (data/custom_costs.csv
      can add technologies missing from the costs index).
    default: data/custom_costs.csv
    provenance: config/config.default.yaml:custom_cost_fn; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: 'crude screening: allow PV on inland water at land-PV cost'
    rung: L1
    note: append CORINE water classes to renewable.solar.corine (and/or solar-hsat)
      — mind that CORINE is an include-list; costs and carrier stay plain 'solar'.
      Sea surfaces remain unreachable (solar is clipped to onshore regions)
  - variant: distinct 'solar-float'-style carrier with own cost and potential (inland
      water)
    rung: L4
    note: copy the renewable.solar block restricted to water corine codes + register
      the carrier + add a costs row via data/custom_costs.csv (L3 part) — AND extend
      the hardcoded onshore-routing tuple in rules/build_electricity.smk determine_availability_matrix
      / build_renewable_profiles rules; note attach_wind_and_solar derives marginal
      cost/efficiency/lifetime from the prefix before the first '-' (supcar), so a
      name like 'solar-float' inherits those attributes from the 'solar' row while
      taking capital_cost from its own row — mirroring how solar-hsat works
  - variant: reservoir-only siting / floating PV capped by reservoir surface area
    rung: L5
    note: no reservoir polygon inventory in the workflow; needs new water-body data
      plus custom exclusion logic in determine_availability_matrix.py
  - variant: colocation with hydro dams (shared connection, inflow shading effects)
    rung: L5
    note: no link between the hydro fleet (attach_hydro) and renewable siting; bespoke
  - variant: marine/offshore floating PV
    rung: L5
    note: requires routing a PV technology to offshore regions (rule edit) plus all
      of the above; no precedent in the code
  where:
  - change: water-surface eligibility for a PV profile
    anchor: renewable.<tech>.corine include-codes -> scripts/determine_availability_matrix.py
      (rule determine_availability_matrix)
    provenance: scripts/determine_availability_matrix.py:grid_codes
  - change: onshore/offshore region routing for any new technology name
    anchor: rules/build_electricity.smk (regions lambdas in determine_availability_matrix
      and build_renewable_profiles rules)
    provenance: rules/build_electricity.smk:determine_availability_matrix; rules/build_electricity.smk:build_renewable_profiles
  - change: carrier attachment and per-carrier cost lookup (supcar prefix behaviour)
    anchor: scripts/add_electricity.py::attach_wind_and_solar
    provenance: scripts/add_electricity.py:attach_wind_and_solar; scripts/add_electricity.py:supcar
  - change: supplying a floating-PV costs row
    anchor: data/custom_costs.csv via scripts/process_cost_data.py::overwrite_costs
      (costs.custom_cost_fn)
    provenance: scripts/process_cost_data.py:overwrite_costs; config/config.default.yaml:custom_cost_fn
  data_dependencies:
  - input: CORINE land-cover raster (water-body classes)
    required_for: any water-surface eligibility proxy
    availability: retrieved by the workflow; Europe-only
  - input: floating-PV cost row (capex/FOM/lifetime)
    required_for: distinct floating-solar carrier
    availability: absent — not in the technology-data costs file; must be user-authored
      in data/custom_costs.csv
  - input: reservoir / water-body polygon inventory
    required_for: reservoir-restricted or hydro-colocated siting
    availability: absent from the workflow
  - input: weather cutout (irradiation over water cells)
    required_for: PV profile on water
    availability: exists by default (same cutout as land PV)
---

## pypsa-eur

### Approach

Not covered. There is no floating-PV carrier, config block, cost row or code path. Do not confuse with 'offwind-float', which is floating WIND and fully covered (own carrier card). The default solar eligibility points away from water twice over: rule wiring sends the solar/solar-hsat availability computation to ONSHORE bus regions (the regions lambda in rules/build_electricity.smk assigns regions_onshore only to ("onwind", "solar", "solar-hsat")), and the CORINE include-list for solar (renewable.solar.corine codes 1-20, 26, 31, 32 out of the 44-class CORINE inventory) contains no water classes. The processed technology-data costs file has no floating- PV row (solar rows present: 'solar', 'solar-utility', 'solar-rooftop' + residential/commercial, 'solar-hsat').

### Mechanism

Absence mechanism, and what generic machinery a floating-PV implementation could reuse: determine_availability_matrix builds eligibility from arbitrary per-technology corine code lists (the atlite pv conversion in build_renewable_profiles is agnostic to what surface the eligible cells are), and attach_wind_and_solar attaches any non-offwind carrier from costs.at[<carrier>, 'capital_cost'] — so the missing pieces are (a) water-surface eligibility, (b) a costs row (injectable via data/custom_costs.csv, since overwrite_costs adds unknown technologies), and (c) the hardcoded onshore-routing tuple in rules/build_electricity.smk that any NEW technology name must be added to.

### Not covered

No floating-PV cost row anywhere; no water-body inventory beyond CORINE raster classes (no reservoir polygons in this chain); no colocation with the hydro fleet (attach_hydro plant locations are not linked to any solar siting); no wave/temperature/evaporation performance effects; offshore (sea-surface) PV additionally falls outside the onshore region geometry entirely, so it is not reachable by corine-code edits alone.
