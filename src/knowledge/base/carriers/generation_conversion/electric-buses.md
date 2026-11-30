---
id: electric-buses
title: Electric buses
summary: 'Battery-electric buses and coaches — urban transit and long-distance bus
  electrification with depot or opportunity charging.

  '
when_to_use:
- electric buses / e-buses
- electrify public transport / transit fleets
- bus depot charging
- trolleybuses / battery buses
- coach electrification
- 'pypsa-eur carrier names: land transport EV (aggregate only — no bus carrier exists)'
- bus fleet electrification
- depot charging for buses
- urban transport decarbonisation
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_energy_totals.py:total other road passenger; scripts/build_energy_totals.py:Motor
      coaches, buses and trolley buses; scripts/build_transport_demand.py:build_transport_demand;
      scripts/prepare_sector_network.py:add_land_transport
  levers:
  - key: sector.land_transport_electric_share
    effect: The only knob touching bus energy — uniform across the whole land transport
      aggregate.
    default: '{2020: 0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85,
      2050: 1}'
    provenance: config/config.default.yaml:land_transport_electric_share; scripts/prepare_sector_network.py:add_land_transport
  - key: sector.transport_electric_efficiency
    effect: Single fleet-wide EV efficiency; blend offline to reflect bus consumption.
    default: '53.19'
    provenance: config/config.default.yaml:transport_electric_efficiency; scripts/prepare_sector_network.py:add_EVs
  boundary:
  - variant: electrify buses together with all road transport
    rung: L1
    note: raise sector.land_transport_electric_share; buses cannot be targeted alone
  - variant: approximate bus electrification by share arithmetic
    rung: L1
    note: fold the bus fraction of road energy (readable from the unused 'total other
      road passenger' column of energy_totals.csv) into the share value offline; parameters
      stay car-like
  - variant: separate bus demand from the road aggregate
    rung: L2
    note: the energy column already exists — carve 'total other road passenger' out
      in build_transport_demand and add a second load block with its own share in
      add_land_transport; localised code edit, no new external data
  - variant: bus-specific charging shape (depot at night, opportunity at stops)
    rung: L3
    note: no bus traffic profile is emitted (rule build_mobility_profiles only outputs
      kfz/pkw); needs a synthetic or measured depot-charging weekly profile
  - variant: bus segment with own config keys and rule outputs
    rung: L4
    note: new outputs through rules build_energy_totals/build_transport_demand plus
      new sector.* keys consumed in add_land_transport
  - variant: transit-network-level modelling (routes, timetables, charger siting)
    rung: L5
    note: far below the model's spatial/behavioural resolution; bespoke components
  where:
  - change: where a bus split of the demand aggregate would be made
    anchor: scripts/build_transport_demand.py::build_transport_demand (rule build_transport_demand)
    provenance: scripts/build_transport_demand.py:build_transport_demand
  - change: unused bus/coach energy column
    anchor: scripts/build_energy_totals.py TrRoad_ene parsing ('total other road passenger')
    provenance: scripts/build_energy_totals.py:total other road passenger
  - change: where bus-specific loads/shares would be added
    anchor: scripts/prepare_sector_network.py::add_land_transport / ::add_EVs
    provenance: scripts/prepare_sector_network.py:add_land_transport; scripts/prepare_sector_network.py:add_EVs
  data_dependencies:
  - input: energy_totals.csv column 'total other road passenger' (+ 'electricity other
      road passenger')
    required_for: any bus demand separation
    availability: exists by default (rule build_energy_totals, JRC-IDEES) but UNUSED
      by the transport chain
  - input: bus depot/opportunity charging profile
    required_for: bus-specific charging representation
    availability: absent — must be sourced or synthesised
---

## pypsa-eur

### Approach

Not covered as a distinct segment. Bus and coach fuel is inside "total road" (Eurostat road balance), which build_transport_demand folds — together with all other road modes and non-electric rail — into ONE driven-km aggregate converted at JRC-IDEES passenger-car efficiency and electrified by the single land_transport_electric_share triplet in add_land_transport. So buses electrify with the fleet, but as car-equivalents (11 kW chargers, 50 kWh batteries, passenger-car plug-in profiles) — no depot charging, route structure or transit scheduling. As with trucks, the segment energy data exists unused: rule build_energy_totals writes a "total other road passenger" column to energy_totals.csv from the JRC-IDEES row "Motor coaches, buses and trolley buses" (with an "electricity other road passenger" counterpart from its "Battery electric vehicles" sub-row), but build_transport_demand never reads it.

### Mechanism

rule build_energy_totals (TrRoad_ene sheet: 'Motor coaches, buses and trolley buses' -> 'total other road passenger') -> energy_totals.csv; rule build_transport_demand collapses total road + total rail - electricity rail; rule compose_network -> add_land_transport -> add_EVs applies the aggregate electric share.

### Not covered

No bus carrier, share key, efficiency, charger rating or availability profile; no distinction urban transit vs coach; no depot/opportunity charging or timetable-driven demand shape; no per-city resolution beyond population-weighted nodes.
