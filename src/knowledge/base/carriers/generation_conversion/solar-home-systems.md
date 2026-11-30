---
id: solar-home-systems
title: Standalone solar home systems
summary: Household-scale off-grid PV kits (panel + battery + a few appliances) — autonomous
  home solar, below mini-grids; nearest model construct is grid-connected rooftop
  PV plus home batteries.
when_to_use:
- solar home systems / SHS
- household off-grid solar kits
- rooftop PV and home batteries
- behind-the-meter solar at household scale
- prosumers / self-consumption
- electrify homes without grid connection
- pay-as-you-go solar
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:insert_electricity_distribution_grid;
      scripts/build_solar_rooftop_potentials.py:indicatormatrix; scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  levers:
  - key: sector.electricity_distribution_grid
    effect: Master switch for the LV layer — prerequisite and sole gate for rooftop
      PV and home batteries (both added inside insert_electricity_distribution_grid).
    default: 'true'
    provenance: config/config.default.yaml:electricity_distribution_grid; scripts/prepare_sector_network.py:insert_electricity_distribution_grid
  - key: existing_capacities.solar_rooftop_ratio
    effect: 'Myopic/perfect foresight: share of the existing PV fleet booked as ''solar
      rooftop'' (LV side) vs utility solar; 0 disables the split.'
    default: '0.5'
    provenance: config/config.default.yaml:solar_rooftop_ratio; scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  - key: sector.transmission_efficiency
    effect: The 'electricity distribution grid' efficiency_static (0.97) prices the
      grid alternative to self-consumption — losses rooftop+battery avoid by sitting
      on the LV bus.
    default: 'electricity distribution grid: {efficiency_static: 0.97}'
    provenance: config/config.default.yaml:transmission_efficiency; scripts/prepare_sector_network.py:lossy_bidirectional_links
  - key: costs.overwrites
    effect: Override 'solar-rooftop', 'home battery storage' or 'home battery inverter'
      cost assumptions in prepare_costs.
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  - key: electricity.renewable_carriers
    effect: '''solar'' must be included for the rooftop potentials input to be built
      at all (conditional input in rule compose_network).'
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, hydro]'
    provenance: config/config.default.yaml:renewable_carriers; rules/compose.smk:solar_rooftop_potentials
  boundary:
  - variant: rooftop PV + home batteries at every node (grid-connected)
    rung: L0
    note: 'default in sector runs — no switch to flip; disabling requires turning
      off the whole LV layer (sector.electricity_distribution_grid: false)'
  - variant: existing rooftop fleet with vintages
    rung: L0
    note: myopic foresight — existing_capacities.solar_rooftop_ratio splits historical
      PV 50/50 by default
  - variant: change rooftop cost vs utility cost split
    rung: L1
    note: costs.overwrites on 'solar-rooftop' / 'solar-utility' rows
  - variant: different rooftop potential assumptions (kW/m2, roof area per person)
    rung: L2
    note: hardcoded 0.1 * 20 in scripts/build_solar_rooftop_potentials.py — edit there
      (no config keys, unlike pypsa-earth)
  - variant: home batteries without rooftop PV (or vice versa)
    rung: L2
    note: both live unconditionally inside insert_electricity_distribution_grid; comment
      out the respective n.add block (rooftop is skipped automatically only if the
      potentials input is empty)
  - variant: true standalone SHS serving demand with no grid link
    rung: L5
    note: requires household/off-grid demand separated from the national load (absent)
      plus isolated bus+PV+battery constructions — bespoke components and data
  - variant: self-consumption tariffs / net metering incentives
    rung: L5
    note: the LP has no tariff layer; only cost-based incentives via the rows above
      are expressible
  where:
  - change: rooftop PV + home battery creation and LV attachment
    anchor: scripts/prepare_sector_network.py::insert_electricity_distribution_grid
      (solar rooftop block, home battery block)
    provenance: scripts/prepare_sector_network.py:insert_electricity_distribution_grid;
      scripts/prepare_sector_network.py:home battery discharger
  - change: rooftop potential computation (hardcoded density assumptions)
    anchor: scripts/build_solar_rooftop_potentials.py (rule build_solar_rooftop_potentials)
    provenance: rules/build_sector.smk:build_solar_rooftop_potentials
  - change: brownfield rooftop split
    anchor: scripts/add_existing_baseyear.py::add_power_capacities_installed_before_baseyear
      (solar_rooftop_ratio branch)
    provenance: scripts/add_existing_baseyear.py:solar_rooftop_ratio
  - change: cost rows
    anchor: scripts/process_cost_data.py::prepare_costs (rows 'solar-rooftop', 'solar-utility',
      'home battery storage', 'home battery inverter')
    provenance: scripts/process_cost_data.py:prepare_costs
  data_dependencies:
  - input: solar_rooftop_potentials.csv (population x 2 kW/person by resource class)
    required_for: rooftop p_nom_max
    availability: must be built (rule build_solar_rooftop_potentials; needs pop_layout_total.nc
      + regions_by_class solar + cutout)
  - input: cost rows solar-rooftop / solar-utility / home battery storage / home battery
      inverter
    required_for: rooftop-vs-utility economics and battery costs
    availability: exists by default (technology-data via rule retrieve_costs)
  - input: IRENA capacity statistics feeding existing renewable capacities
    required_for: brownfield rooftop split in myopic runs
    availability: retrieved by the workflow (existing-capacity inputs of rule compose_network)
  - input: household off-grid demand data
    required_for: true standalone SHS variant
    availability: absent — user-provided
---

## pypsa-eur

### Approach

Not covered as standalone off-grid systems (a European model has no unelectrified households to serve — demand is metered national load). The grid-connected behind-the-meter analogue IS covered by default in sector runs, inside insert_electricity_distribution_grid: (a) "solar rooftop" generators on each node's "low voltage" bus, extendable up to a potential from rule build_solar_rooftop_potentials — which HARDCODES 0.1 kW/m2 x 20 m2/person (i.e. 2 kW/person, population from the clustered pop layout, binned by solar resource class); rooftop shares the utility solar p_max_pu profile and gets the "solar-rooftop" cost row, while pre-existing "solar" generators are re-priced to "solar-utility"; (b) a "home battery" bus + Store per node with separate charger/discharger Links (cost rows "home battery storage" / "home battery inverter") — added UNCONDITIONALLY whenever the distribution grid option is on: unlike pypsa-earth there is no separate home-battery switch. In myopic/perfect foresight, the EXISTING PV fleet is split between rooftop and utility by existing_capacities.solar_rooftop_ratio (default 0.5): add_existing_baseyear relabels that share of historical solar capacity per vintage as "solar rooftop" on the LV side.

### Mechanism

Sector workflow: rule compose_network (prepare_sector_network.py) -> insert_electricity_distribution_grid (gated by sector.electricity_distribution_grid), consuming solar_rooftop_potentials.csv (only produced when "solar" is in electricity.renewable_carriers). Brownfield rooftop: scripts/add_existing_baseyear.py add_power_capacities_installed_before_baseyear (solar_rooftop_ratio parameter).

### Not covered

Off-grid/autonomous operation (rooftop and home battery hang behind the extendable distribution link — they can always trade with the grid), household-level resolution (one aggregate LV bus per cluster region), SHS adoption/access economics, DC appliance loads. The rooftop potential assumptions (kW/m2, m2/person) are HARDCODED in build_solar_rooftop_potentials.py — pypsa-earth exposes them as config, eur does not. No rooftop in the electricity-only workflow (no LV layer there; all solar is utility-scale from build_renewable_profiles).
