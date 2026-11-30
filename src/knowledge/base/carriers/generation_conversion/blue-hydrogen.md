---
id: blue-hydrogen
title: Blue hydrogen (steam methane reforming with CCS)
summary: 'Hydrogen from natural gas via steam methane reforming (SMR), with and without
  carbon capture — the fossil competitor to electrolytic hydrogen on the H2 bus.

  '
when_to_use:
- blue hydrogen
- grey hydrogen / fossil hydrogen
- steam methane reforming / SMR
- SMR with carbon capture / SMR CCS
- gas-to-hydrogen
- hydrogen from natural gas
- capture rate of hydrogen production
- ban fossil hydrogen
- 'pypsa-eur carrier names: SMR, SMR CC'
- blue hydrogen / SMR with CCS
- 'steam methane reforming (SMR) — NOTE naming: in this model SMR means steam methane
  reforming, NOT small modular reactor'
- grey vs blue hydrogen mix
- gas-to-hydrogen with carbon capture
- coal gasification hydrogen with CC
- enforce a blue hydrogen share
- 'known in pypsa-eur as: SMR, SMR CC'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_h2_gas_infrastructure; scripts/prepare_sector_network.py:SMR
      CC; scripts/prepare_sector_network.py:cc_fraction; scripts/add_brownfield.py:add_brownfield
  levers:
  - key: sector.SMR
    effect: Adds/removes the uncaptured (grey) SMR route.
    default: 'true'
    provenance: config/config.default.yaml:SMR; scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  - key: sector.SMR_cc
    effect: Adds/removes the capture-equipped (blue) SMR route.
    default: 'true'
    provenance: config/config.default.yaml:SMR_cc; scripts/prepare_sector_network.py:SMR
      CC
  - key: sector.cc_fraction
    effect: Captured share of the gas CO2 in SMR CC (rest vents to atmosphere); shared
      with the bioH2 route (default off).
    default: '0.9'
    provenance: config/config.default.yaml:cc_fraction; scripts/prepare_sector_network.py:cc_fraction
  - key: sector.gas_network
    effect: true feeds SMR from nodal, entry-point-limited gas buses; false collapses
      to a single EU gas bus with unlimited supply at the fuel price.
    default: 'true'
    provenance: config/config.default.yaml:gas_network; scripts/prepare_sector_network.py:add_carrier_buses
  - key: sector.co2_sequestration_potential
    effect: Per-horizon cap (MtCO2/a) on total sequestration — the ultimate sink limiting
      how much SMR CC capture is worth (carbon-management family owns details).
    default: 0 in 2020 ramping to 250 by 2045/2050
    provenance: config/config.default.yaml:co2_sequestration_potential; scripts/solve_network.py:add_co2_sequestration_limit
  - key: costs.overwrites
    effect: Override 'SMR' / 'SMR CC' investment, efficiency or lifetime (or use data/custom_costs.csv
      rows via costs.custom_cost_fn).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: blue + grey hydrogen as investment options
    rung: L0
    note: default — SMR and SMR CC both true at every node
  - variant: blue-only (no unabated grey H2)
    rung: L1
    note: 'sector.SMR: false, keep SMR_cc true'
  - variant: no fossil hydrogen at all
    rung: L1
    note: 'sector.SMR: false and sector.SMR_cc: false'
  - variant: different capture rate
    rung: L1
    note: sector.cc_fraction (0-1); with default configs it only affects SMR CC since
      bioH2 is off
  - variant: existing SMR fleet as brownfield capacity
    rung: L2
    note: no data hook — add non-extendable SMR links with p_nom/build_year in add_h2_gas_infrastructure
  - variant: cap the blue share of hydrogen supply
    rung: L5
    note: no share machinery; custom constraint over SMR-link vs electrolysis-link
      dispatch via the custom_extra_functionality hook
  - variant: upstream methane leakage / well-to-gate emissions
    rung: L2
    note: no representation; simplest faithful edit is an extra co2 atmosphere output
      coefficient on the SMR links (or on the gas supply generators) in add_h2_gas_infrastructure
  - variant: ATR or methane pyrolysis as alternative routes
    rung: L3
    note: clone the SMR CC block with new cost rows (technology-data has none wired;
      rows must be added via data/custom_costs.csv)
  where:
  - change: SMR / SMR CC link creation (efficiencies, CO2 split, siting)
    anchor: scripts/prepare_sector_network.py::add_h2_gas_infrastructure (SMR and
      SMR CC blocks)
    provenance: scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  - change: capture-rate energetics
    anchor: sector.cc_fraction consumed in the SMR CC efficiency2/efficiency3 terms
    provenance: scripts/prepare_sector_network.py:cc_fraction; config/config.default.yaml:cc_fraction
  - change: cost rows
    anchor: scripts/process_cost_data.py::prepare_costs / ::overwrite_costs (rows
      'SMR', 'SMR CC')
    provenance: scripts/process_cost_data.py:prepare_costs
  - change: custom blue-share or leakage constraints
    anchor: solve_network.py::extra_functionality custom_extra_functionality hook
    provenance: scripts/solve_network.py:custom_extra_functionality
  data_dependencies:
  - input: cost rows 'SMR', 'SMR CC', 'gas' (fuel price + CO2 intensity)
    required_for: both routes' economics and emissions
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: nodal gas buses with entry-point-limited supply (gas network chain)
    required_for: gas feedstock (see fossil-fuel-supply / natural-gas-pipelines carrier
      cards)
    availability: must be built (build_gas_network / build_gas_input_locations); default
      in sector workflow
  - input: co2 stored buses + sequestration potentials
    required_for: SMR CC captured CO2 disposal
    availability: exists by default (add_co2_tracking; rule build_co2_sequestration_potentials)
---

## pypsa-eur

### Approach

Both routes are ON by default. add_h2_gas_infrastructure adds at every node two extendable Links from the gas bus (nodal, since sector.gas_network is true) to the nodal H2 bus: "SMR" (sector.SMR: true) with efficiency from the "SMR" cost row and ALL gas CO2 emitted to "co2 atmosphere" (efficiency2 = gas CO2 intensity) — the grey route; and "SMR CC" (sector.SMR_cc: true) with efficiency from the "SMR CC" cost row, a fraction sector.cc_fraction (0.9) of the gas CO2 captured to the co2 stored buses (bus3 = spatial.co2.nodes) and the remaining 10% to atmosphere. Captured CO2 then competes for sequestration or utilisation through the CO2 network/storage chain (carbon-management family). Because the gas input is the real gas system (entry-point-limited supply, pipelines, biogas blending), blue H2 siting interacts with gas grid geography; the H2 output competes head-on with the unconditional "H2 Electrolysis" Links on the same buses. In myopic runs, built SMR/SMR CC capacity is carried across horizons as vintaged fixed assets by add_brownfield.

### Mechanism

rule compose_network -> add_h2_gas_infrastructure (SMR and SMR CC blocks, after methanation/coal_cc). Cost rows "SMR" and "SMR CC" from rule process_cost_data. CO2 flows are plain multilink outputs — no dedicated capture asset; the capture premium is entirely in the "SMR CC" cost row plus cc_fraction energetics.

### Not covered

No autothermal reforming (ATR) or gas-splitting/pyrolysis (turquoise) route — SMR is the only gas-to-H2 technology. No existing SMR fleet: both links are greenfield extendable with no brownfield data source (add_existing_baseyear has no H2 branch). No upstream methane leakage accounting on the gas supply. The capture rate is the shared sector.cc_fraction (also used by the bioH2 route, default off — with defaults it is effectively SMR-specific), not a per-technology attribute. No retrofit coupling between SMR and SMR CC (independent candidates; the model can build either freely). No coal-gasification hydrogen ("coal CC" is a power-plant link, not an H2 route).
