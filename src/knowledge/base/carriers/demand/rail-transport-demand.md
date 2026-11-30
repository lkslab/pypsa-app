---
id: rail-transport-demand
title: Rail transport demand
summary: 'Energy demand of railways (electric traction plus diesel/oil rail), its
  split from road transport, and how/where it appears as network loads.

  '
when_to_use:
- add or change rail / railway / train energy demand
- electrify railways / rail electrification scenario
- diesel trains / rail oil demand
- metro / tram / urban rail electricity
- hydrogen trains
- where does rail demand go in the model
- scale rail freight or passenger demand
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_energy_totals.py:total rail;scripts/build_transport_demand.py:electricity
      rail;scripts/prepare_sector_network.py:determine_emission_sectors
  levers:
  - key: sector.transport
    effect: Toggling transport off also removes the non-electric-rail share folded
      into land transport (and the 'rail non-elec' emission sector).
    default: 'true'
    provenance: config/config.default.yaml:transport;scripts/prepare_sector_network.py:rail
      non-elec
  - key: energy.energy_totals_year
    effect: Statistics year fixing rail totals and the electric share.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year;scripts/build_transport_demand.py:energy_totals_year
  boundary:
  - variant: scale rail demand independently of road
    rung: L3
    note: No config key; edit the rail columns of the energy_totals.csv resource (or
      the JRC-IDEES-derived pipeline in build_energy_totals.py).
  - variant: model rail electrification over time (shift diesel rail to electricity)
    rung: L2
    note: Small edit in build_transport_demand.py (reduce the 'total rail' - 'electricity
      rail' term) plus a matching addition to the electricity load; no key exists.
  - variant: add an explicit rail load with its own profile
    rung: L4
    note: Pop-weighted rail columns already reach prepare_sector_network via pop_weighted_energy_totals;
      a new load needs code there plus (for a profile) a new rule/input.
  - variant: hydrogen trains
    rung: L5
    note: No carrier/option; bespoke component logic.
  where:
  - change: fold of non-electric rail into land transport
    anchor: scripts/build_transport_demand.py:build_transport_demand (energy_totals_transport)
    provenance: scripts/build_transport_demand.py:energy_totals_transport
  - change: rail columns of the energy totals
    anchor: scripts/build_energy_totals.py (rule build_energy_totals)
    provenance: scripts/build_energy_totals.py:electricity rail;rules/build_sector.smk:rule
      build_energy_totals
  - change: adding an explicit rail load
    anchor: scripts/prepare_sector_network.py (pop_weighted_energy_totals is in scope
      of the main block)
    provenance: scripts/prepare_sector_network.py:pop_weighted_energy_totals
  data_dependencies:
  - input: JRC-IDEES transport sheets + eurostat balances (rail rows)
    required_for: rail totals and passenger/freight/electric splits
    availability: must be built (retrieved; Europe only)
  - input: pop_weighted_energy_totals.csv
    required_for: any nodal rail treatment
    availability: must be built (rule build_population_weighted_energy_totals)
  demand_dimensions:
    driver: Country rail final energy from JRC-IDEES/eurostat ('total rail', 'electricity
      rail')
    spatial: Population weighting (pop_weighted_energy_totals); electric rail implicitly
      follows the measured load's spatial distribution
    temporal: No own profile — diesel rail inherits the land-transport traffic profile;
      electric rail inherits the historical load shape
    scenario: Fixed by energy.energy_totals_year; no per-year rail dict exists
---

## pypsa-eur

### Approach

Rail energy is carried in the energy totals ('total rail', 'electricity rail', with passenger/freight sub-columns from JRC-IDEES) but no dedicated rail load is added to the network. Non-electric rail is folded into the land-transport km-driven demand pool; electric rail is left inside the measured base electricity load.

### Mechanism

build_energy_totals.py constructs 'total rail' and 'electricity rail' (and 'total rail passenger'/'total rail freight' splits, filled for non-IDEES countries by fuel-wise rail fractions). scripts/build_transport_demand.py forms the transport pool as 'total road' + 'total rail' - 'electricity rail', so diesel rail is served through the land-transport drivetrain split. The 'electricity rail' subtraction is the only place the column is consumed; no rail component or carrier exists in prepare_sector_network.py, i.e. electric rail consumption remains implicitly part of the historical electricity demand time series and is never modelled separately. Rail emissions enter CO2 accounting via the 'rail non-elec' sector in determine_emission_sectors.

### Not covered

No explicit rail load, profile or carrier; no rail electrification lever (the elec share is fixed by the statistics year); no hydrogen/battery trains; rail demand cannot be scaled independently of road via config.
