---
id: hydrogen-aircraft
title: Hydrogen aircraft
summary: 'Hydrogen-powered aviation — H2 combustion or fuel-cell aircraft, liquid
  hydrogen at airports, and hydrogen''s share of aviation energy demand.

  '
when_to_use:
- hydrogen planes / H2 aircraft
- hydrogen aviation share
- liquid hydrogen at airports
- aviation decarbonisation beyond SAF
- zero-emission flight
- 'pypsa-eur carrier names: kerosene for aviation, methanol-to-kerosene, H2 liquefaction
  (no hydrogen aviation carrier exists)'
- hydrogen aviation
- decarbonise air travel with hydrogen
- zero-emission aircraft
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_aviation; scripts/prepare_sector_network.py:kerosene
      for aviation; scripts/prepare_sector_network.py:methanol-to-kerosene; scripts/prepare_sector_network.py:add_shipping;
      scripts/prepare_sector_network.py:determine_emission_sectors; config/config.default.yaml:aviation_demand_factor
  levers:
  - key: sector.aviation
    effect: Gate for aviation demand — false removes the kerosene load entirely (a
      crude 'aviation solved elsewhere' switch).
    default: 'true'
    provenance: config/config.default.yaml:aviation; scripts/prepare_sector_network.py:add_aviation
  - key: sector.aviation_demand_factor
    effect: Scales total aviation energy — the hook for demand-reduction or growth
      scenarios (and a crude proxy for efficiency gains of new aircraft).
    default: '1.0'
    provenance: config/config.default.yaml:aviation_demand_factor; scripts/prepare_sector_network.py:add_aviation
  - key: sector.methanol.methanol_to_kerosene
    effect: true adds the methanol+H2 -> kerosene conversion Link — an indirect hydrogen-to-aviation
      pathway (via e-methanol), the closest existing thing to H2 flight.
    default: 'false'
    provenance: config/config.default.yaml:methanol_to_kerosene; scripts/prepare_sector_network.py:add_aviation
  - key: sector.regional_oil_demand
    effect: true (default) resolves 'kerosene for aviation' demand buses per node;
      false pools them at one EU bus.
    default: 'true'
    provenance: config/config.default.yaml:regional_oil_demand; scripts/prepare_sector_network.py:define_spatial
  boundary:
  - variant: decarbonise aviation with drop-in e-kerosene (no aircraft change)
    rung: L0
    note: automatic under a tight CO2 budget — Fischer-Tropsch fuel enters the same
      oil bus the kerosene Link draws from; see the e-kerosene-saf carrier card
  - variant: reduced/grown aviation demand
    rung: L1
    note: sector.aviation_demand_factor
  - variant: hydrogen share of aviation demand
    rung: L2
    note: 'no key exists; localised edit in add_aviation mirroring add_shipping''s
      H2 block: an aviation_hydrogen_share read via get(), an H2 Load on spatial.h2.nodes
      (or an LH2 bus) with an H2-aircraft efficiency assumption, and the kerosene
      p_set scaled to the remainder; new config key threaded through options'
  - variant: liquid hydrogen supply at airports
    rung: L2
    note: pattern-copy the hydrogen entry of add_shipping's supply dict (H2 bus to
      a demand bus, 'H2 liquefaction' capital cost and electricity input on the link,
      cost row exists) into the aviation load's bus choice
  - variant: grounded H2-aircraft efficiency/cost and airport-resolved demand
    rung: L3
    note: needs an H2-aircraft assumption row (nothing in the referenced cost data)
      and an airports dataset for spatial placement (none in the repo — aviation is
      population-weighted)
  - variant: endogenous kerosene-vs-H2 aircraft competition, fleet turnover
    rung: L5
    note: demand shares would be exogenous even after the L2 edit; real competition
      needs new decision variables/constraints and fleet dynamics
  where:
  - change: aviation demand construction and where an H2 share would be carved out
    anchor: scripts/prepare_sector_network.py::add_aviation (rule compose_network)
    provenance: scripts/prepare_sector_network.py:add_aviation
  - change: the liquefaction pattern to copy for airport LH2
    anchor: scripts/prepare_sector_network.py::add_shipping (hydrogen entry of the
      supply dict, 'H2 liquefaction' cost row)
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/prepare_sector_network.py:H2
      liquefaction
  - change: methanol-to-kerosene route
    anchor: scripts/prepare_sector_network.py::add_aviation (methanol_to_kerosene
      branch)
    provenance: scripts/prepare_sector_network.py:methanol-to-kerosene
  - change: aviation emissions in the CO2 baseline (gated by sector.industry)
    anchor: scripts/prepare_sector_network.py::determine_emission_sectors
    provenance: scripts/prepare_sector_network.py:determine_emission_sectors
  data_dependencies:
  - input: energy_totals columns 'total domestic aviation' / 'total international
      aviation'
    required_for: aviation demand magnitude
    availability: exists by default (rule build_energy_totals)
  - input: nodal H2 buses + 'H2 liquefaction' cost row
    required_for: any H2-aviation edit
    availability: exists by default in sector runs
  - input: H2-aircraft efficiency/cost assumptions
    required_for: grounded conversion of aviation energy to H2 demand
    availability: absent — assumption or new costs row needed
  - input: airport locations/traffic dataset
    required_for: airport-resolved demand placement
    availability: absent (aviation is population-weighted; only ports exist for shipping)
---

## pypsa-eur

### Approach

Not covered — aviation is 100% kerosene by construction. add_aviation turns total domestic + international aviation energy (population- weighted per node, scaled by aviation_demand_factor) into a "kerosene for aviation" Load fed by a free Link from the EU oil bus that emits fossil-kerosene CO2 to the atmosphere. There is no hydrogen (or electric) aviation share key anywhere in the config. Decarbonisation happens only via drop-in fuels upstream on the SAME oil bus: Fischer-Tropsch e-kerosene (add_industry, always available) blends in indistinguishably, and sector.methanol.methanol_to_kerosene (default false) adds an explicit methanol+H2-to-kerosene route feeding the kerosene buses. The building blocks for an H2-aviation edit do exist elsewhere: nodal H2 buses, and the "shipping hydrogen" link in add_shipping that charges the "H2 liquefaction" capital cost and electricity input on the way from the H2 bus, which an airport LH2 chain can copy. A notable accounting quirk: the historical aviation emissions entering the CO2 budget baseline ("domestic aviation", "international aviation" in determine_emission_sectors) are gated by sector.industry, not sector.aviation.

### Mechanism

rule compose_network -> add_aviation (gated by sector.aviation): kerosene bus/Load/Link per spatial.oil.kerosene (nodal with regional_oil_demand true, default; else one EU bus); optional methanol-to-kerosene Link. E-kerosene supply-side: the Fischer-Tropsch Link in add_industry outputs onto spatial.oil.nodes, from which the kerosene Link draws.

### Not covered

Any hydrogen aircraft: no share key, no LH2-at-airport infrastructure, no H2-aircraft efficiency or cost data, no airport spatial layer (aviation demand is spread by population — there is no airports dataset in the workflow, unlike ports for shipping). No aircraft fleet or non-CO2 climate effects either. Aviation demand is price-inelastic and flat (annual average p_set).
