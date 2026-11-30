---
id: cooking-energy-demand
title: Cooking energy demand
summary: Household and commercial energy used for cooking — a distinct end-use in
  energy balances, prominent in clean-cooking transitions.
when_to_use:
- cooking energy
- clean cooking transition
- cookstoves
- LPG / biomass / electric cooking
- traditional fuel use in households
- shift cooking from firewood to electricity
- catering energy demand
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_energy_totals.py:total residential cooking; scripts/build_energy_totals.py:Catering;
      scripts/build_energy_totals.py:FC_OTH_HH_E_CK; scripts/build_swiss_energy_balances.py:electricity
      residential cooking
  levers:
  - key: energy.energy_totals_year
    effect: Year of the JRC/Eurostat totals containing the cooking columns.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year; rules/build_sector.smk:energy_totals_year
  boundary:
  - variant: Today's electric cooking in the load
    rung: L0
    note: Implicit in the historical base electricity load; nothing to configure.
  - variant: Explicit cooking load (electric and/or gas)
    rung: L3
    note: The totals already exist ('total residential cooking', 'electricity residential
      cooking' per country/year) — the work is wiring them into pop-weighted totals
      consumed by prepare_sector_network and coding a load + base-load subtraction
      (L2 code on top of existing data; a cooking profile would be new data).
  - variant: Cooking electrification scenario
    rung: L5
    note: No share/scenario mechanism exists; needs new config keys and demand-shifting
      logic (the earth fuel_shares pattern is a template).
  where:
  - change: Where the cooking columns are built
    anchor: scripts/build_energy_totals.py:idees_per_country ('Cooking' / 'Catering'
      rows) and update_residential_from_eurostat (FC_OTH_HH_E_CK)
    provenance: scripts/build_energy_totals.py:idees_per_country; scripts/build_energy_totals.py:update_residential_from_eurostat
  - change: Where the EU-average cooking split fills Eurostat-only countries
    anchor: scripts/build_energy_totals.py:build_energy_totals (uses = ['space', 'cooking',
      'water'] block)
    provenance: scripts/build_energy_totals.py:build_energy_totals
  - change: Where a cooking load would be added
    anchor: 'scripts/prepare_sector_network.py (pattern: agriculture electricity load;
      subtraction pattern: build_heat_demand)'
    provenance: scripts/prepare_sector_network.py:agriculture electricity
  data_dependencies:
  - input: JRC-IDEES RES_hh_fec 'Cooking' / SER_hh_fec 'Catering' + Eurostat FC_OTH_HH_E_CK
    required_for: Cooking totals per country
    availability: exists by default (in energy_totals.csv), Europe only
  - input: Cooking intraday profile
    required_for: An hourly cooking load
    availability: absent
  demand_dimensions:
    driver: JRC/Eurostat cooking final energy per country and year (columns exist;
      unused for loads)
    spatial: Would follow population weighting (build_population_weighted_energy_totals)
      if wired in
    temporal: None modelled; electric cooking implicitly follows the measured base
      load
    scenario: None; only energy_totals_year selection
---

## pypsa-eur

### Approach

Cooking is EXTRACTED but not modelled as a load — grounded fold-in with named columns. build_energy_totals reads JRC-IDEES residential sheet RES_hh_fec row 'Cooking' into 'total residential cooking' / 'electricity residential cooking' and tertiary sheet SER_hh_fec row 'Catering' into 'total services cooking' / 'electricity services cooking'; Eurostat codes FC_OTH_HH_E_CK fill non-IDEES countries, and the Swiss balances provide 'electricity residential cooking' (Kochherde). These columns are used internally (e.g. EU28-average splits of Eurostat residuals across space/cooking/water), but grep shows NO use in prepare_sector_network: no cooking load, carrier or subtraction. Electric cooking is implicitly inside the historical base electricity load; NON-electric cooking fuel (gas/LPG) is not represented as any network demand at all — there are no residential gas/oil loads in the eur sector network (fossil demand arises only endogenously via boilers/CHP serving heat).

### Mechanism

rule build_energy_totals (JRC 'Cooking'/'Catering' rows, Eurostat FC_OTH_HH_E_CK) -> energy_totals.csv columns; no network consumer reads them.

### Not covered

Cooking load/carrier, stove efficiencies, cooking electrification scenarios; the fate of non-electric cooking energy (dropped from the network demand).
