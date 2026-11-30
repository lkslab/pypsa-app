---
id: concentrated-solar-power
title: Concentrated solar power (CSP)
summary: 'Solar-thermal power plants concentrating direct irradiation (tower or trough),
  optionally with thermal energy storage (TES) that decouples solar collection from
  electric dispatch.

  '
when_to_use:
- add CSP / concentrated solar
- solar tower / solar thermal power plant
- parabolic trough
- solar with built-in thermal storage
- dispatchable solar
- CSP with molten salt storage
- 'pypsa-eur: no csp carrier exists; nearest terms: solar, solar-hsat, solar thermal
  (heat only), csp-tower cost rows'
- csp_model simple vs advanced
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_renewable_profiles.py:getattr(cutout, resource.pop("method"));
      rules/build_electricity.smk:determine_availability_matrix; scripts/add_electricity.py:attach_wind_and_solar;
      scripts/process_cost_data.py:overwrite_costs; scripts/prepare_sector_network.py:solar
      thermal
  levers:
  - key: electricity.renewable_carriers
    effect: Where a new 'csp' carrier would have to be registered for its profile
      to be built and attached (no csp entry exists or is valid today without the
      accompanying renewable block and rule edits).
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, hydro]'
    provenance: config/config.default.yaml:renewable_carriers; rules/build_electricity.smk:input_profile_tech
  - key: electricity.extendable_carriers.Generator
    effect: Where the new carrier would be made optimisable.
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
      CCGT]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_wind_and_solar
  - key: costs.custom_cost_fn
    effect: The data hook for supplying a 'csp' costs row (aliasing the dormant csp-tower
      values) — overwrite_costs adds technologies that do not yet exist in the costs
      index.
    default: data/custom_costs.csv
    provenance: config/config.default.yaml:custom_cost_fn; scripts/process_cost_data.py:overwrite_costs
  - key: sector.solar_thermal
    effect: 'NOT CSP: enables flat-plate solar thermal collectors for HEAT buses in
      sector runs (nearest existing solar-thermal representation).'
    default: 'true'
    provenance: config/config.default.yaml:solar_thermal; scripts/prepare_sector_network.py:solar
      thermal
  boundary:
  - variant: 'cheapest screening proxy: treat CSP as PV-like firm-ish solar'
    rung: L1
    note: no honest config proxy exists; the closest is the existing 'solar'/'solar-hsat'
      carriers (no storage coupling, wrong resource physics — CSP uses direct irradiation
      only). Use only to bound total solar buildout, not to study dispatchability
  - variant: CSP as a plain (storage-less) generator carrier
    rung: L4
    note: 'new renewable.csp block (atlite conversion method + eligibility params)
      + carrier registration is NOT enough: the onshore-region routing tuples in rules/build_electricity.smk
      determine_availability_matrix and build_renewable_profiles rules must be extended
      with the new name, and a ''csp'' costs row supplied via data/custom_costs.csv
      (csp-tower values are already in the retrieved costs data); attach_wind_and_solar
      then handles it like any onshore carrier'
  - variant: CSP with optimisable TES (collector field -> heat store -> power block)
    rung: L5
    note: no component machinery exists; needs bespoke construction (dedicated csp
      heat bus per node, Store from 'csp-tower TES', Link from 'csp-tower power block')
      — the earth model's add_extra_components attach_stores csp branch is a design
      template, but none of that code exists in pypsa-eur
  - variant: parabolic trough vs tower
    rung: L5
    note: same as above plus trough cost rows (only csp-tower rows ship in technology-data);
      collector-geometry-specific resource conversion is an atlite-side question
  - variant: solar heat for district heating (often confused with CSP)
    rung: L0
    note: already covered by sector.solar_thermal collectors on heat buses — heat
      only, no power block; see the solar-thermal carrier card
  where:
  - change: onshore-region routing for any new technology name
    anchor: rules/build_electricity.smk (regions lambdas in rules determine_availability_matrix
      and build_renewable_profiles, tuple ("onwind", "solar", "solar-hsat"))
    provenance: rules/build_electricity.smk:determine_availability_matrix; rules/build_electricity.smk:build_renewable_profiles
  - change: resource-method dispatch for a csp profile
    anchor: scripts/build_renewable_profiles.py (func = getattr on the cutout with
      resource.method)
    provenance: scripts/build_renewable_profiles.py:getattr(cutout, resource.pop("method"))
  - change: carrier attachment + per-carrier cost lookup
    anchor: scripts/add_electricity.py::attach_wind_and_solar (non-offwind branch,
      costs.at[car, ...])
    provenance: scripts/add_electricity.py:attach_wind_and_solar
  - change: supplying csp cost rows
    anchor: data/custom_costs.csv via scripts/process_cost_data.py::overwrite_costs
      (rows can add new technologies)
    provenance: scripts/process_cost_data.py:overwrite_costs; config/config.default.yaml:custom_cost_fn
  - change: bespoke TES/power-block components
    anchor: no anchor exists — new code, most naturally alongside attach_stores in
      scripts/add_electricity.py or in prepare_sector_network.py
    provenance: scripts/add_electricity.py:attach_stores
  data_dependencies:
  - input: technology-data cost rows 'csp-tower', 'csp-tower TES', 'csp-tower power
      block'
    required_for: costing a csp implementation
    availability: exists by default in the retrieved/processed costs file — currently
      read by nothing
  - input: weather cutout with irradiation fields (default europe-2013-sarah3-era5
      includes SARAH-3 irradiation)
    required_for: any csp resource profile
    availability: retrieved by default; whether the atlite version in the environment
      provides a csp conversion method must be verified against atlite, not this repo
  - input: CORINE/natura rasters
    required_for: siting eligibility of a new csp block
    availability: retrieved by the workflow
  - input: existing CSP fleet data
    required_for: brownfield CSP (Spain etc.)
    availability: absent from the default chain for csp (powerplantmatching CSP would
      need custom mapping)
---

## pypsa-eur

### Approach

Not covered. There is no 'csp' carrier, no renewable.csp config block, and no CSP-related code anywhere in config.default.yaml, scripts/ or rules/ at this ref (the string 'csp' does not occur in any of them). Two adjacent things DO exist and must not be confused with CSP power: (1) the retrieved technology-data costs file contains ready 'csp-tower', 'csp-tower TES' and 'csp-tower power block' rows (visible in the processed costs output of rule process_cost_data) — cost data with no consumer; (2) solar THERMAL collectors for heat exist in sector runs (sector.solar_thermal + the solar_thermal config block add '<heat system> solar thermal' collector generators onto heat buses in prepare_sector_network.py) — heat supply, not electricity generation, and without concentration optics. Unlike pypsa-earth, which ships a fully wired renewable.csp block, pypsa-eur offers no config path to CSP.

### Mechanism

Absence mechanism, and why partial plumbing exists: profile generation is generic — build_renewable_profiles.py dispatches on the configured resource method via 'func = getattr(cutout, resource.pop("method"))', so an atlite conversion method other than pv/wind can in principle be configured per technology block. But the rule wiring is NOT generic for new technology names: in rules/build_electricity.smk both determine_availability_matrix and build_renewable_profiles route a technology to ONSHORE regions only if its name is in the hardcoded tuple ("onwind", "solar", "solar-hsat") — any other name (e.g. 'csp') would be treated as offshore. On the attachment side, attach_wind_and_solar prices a non-offwind carrier from costs.at[<carrier>, 'capital_cost'] and takes marginal cost/efficiency/lifetime from the carrier's prefix before the first '-' (supcar), so a 'csp' carrier needs a 'csp' costs row — data/custom_costs.csv CAN inject brand-new technology rows (overwrite_costs concatenates technologies missing from the index).

### Not covered

Everything CSP-specific: no direct-normal-irradiation resource assessment, no collector-field/TES/power-block component structure (the earth model's attach_stores csp machinery has no eur counterpart), no dispatchable-solar representation of any kind. The csp-tower cost rows are dormant data. Solar thermal collectors cannot produce electricity (they feed heat buses only).
