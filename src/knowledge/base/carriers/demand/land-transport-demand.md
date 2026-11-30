---
id: land-transport-demand
title: Land transport demand (road vehicles)
summary: 'Final energy demand of road vehicles (cars, trucks, buses), split exogenously
  into electric (EV), hydrogen fuel-cell (FCEV) and internal-combustion (ICE) drivetrains,
  with a weekly traffic profile and temperature-dependent corrections.

  '
when_to_use:
- add electric vehicles / EVs to the model
- change EV or hydrogen car uptake
- model road transport / car / truck energy demand
- electrify transport
- how much electricity do EVs need
- fuel cell vehicles / FCEV share
- petrol / diesel / gasoline demand for cars
- transport decarbonisation scenario
- change the driving / charging profile of vehicles
- vehicle fleet assumptions (number of cars, fuel efficiency)
- 'known in pypsa-eur as: land transport oil, land transport demand'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_transport_demand.py:build_transport_demand;scripts/prepare_sector_network.py:add_land_transport;scripts/build_energy_totals.py:build_transport_data
  levers:
  - key: sector.transport
    effect: Toggles the land-transport block on/off.
    default: 'true'
    provenance: config/config.default.yaml:transport;scripts/prepare_sector_network.py:add_land_transport
  - key: sector.land_transport_electric_share
    effect: EV share per investment year (dict 2020-2050); read via get() in add_land_transport.
    default: '2020: 0 ... 2050: 1'
    provenance: config/config.default.yaml:land_transport_electric_share;scripts/prepare_sector_network.py:land_transport_{engine}_share
  - key: sector.land_transport_fuel_cell_share
    effect: FCEV share per investment year.
    default: 0 for all years
    provenance: config/config.default.yaml:land_transport_fuel_cell_share;scripts/prepare_sector_network.py:land_transport_{engine}_share
  - key: sector.land_transport_ice_share
    effect: ICE share per investment year; the three shares must sum to 1.
    default: '2020: 1 ... 2050: 0'
    provenance: config/config.default.yaml:land_transport_ice_share;scripts/prepare_sector_network.py:land_transport_{engine}_share
  - key: sector.transport_electric_efficiency
    effect: EV drivetrain efficiency in km/MWh-equivalent terms (53.19 = MWh/100km
      basis) converting km demand to electricity.
    default: '53.19'
    provenance: config/config.default.yaml:transport_electric_efficiency;scripts/prepare_sector_network.py:transport_electric_efficiency
  - key: sector.transport_fuel_cell_efficiency
    effect: FCEV efficiency converting km demand to H2.
    default: '30.003'
    provenance: config/config.default.yaml:transport_fuel_cell_efficiency;scripts/prepare_sector_network.py:transport_fuel_cell_efficiency
  - key: sector.transport_ice_efficiency
    effect: ICE efficiency converting km demand to oil.
    default: '16.0712'
    provenance: config/config.default.yaml:transport_ice_efficiency;scripts/prepare_sector_network.py:transport_ice_efficiency
  - key: sector.transport_heating_deadband_lower
    effect: Deadband below which vehicle energy use rises (with transport_heating_deadband_upper
      for cooling).
    default: '15.0'
    provenance: config/config.default.yaml:transport_heating_deadband_lower;scripts/build_transport_demand.py:transport_heating_deadband_lower
  - key: sector.ICE_lower_degree_factor
    effect: '% extra ICE energy per degree below deadband (with ICE_upper_degree_factor
      above).'
    default: '0.375'
    provenance: config/config.default.yaml:ICE_lower_degree_factor;scripts/build_transport_demand.py:ICE_lower_degree_factor
  - key: sector.EV_lower_degree_factor
    effect: '% extra EV energy per degree below deadband (with EV_upper_degree_factor
      above), applied in get_temp_efficency.'
    default: '0.98'
    provenance: config/config.default.yaml:EV_lower_degree_factor;scripts/prepare_sector_network.py:EV_lower_degree_factor
  - key: energy.energy_totals_year
    effect: Reporting year of energy balances and vehicle stock used as the demand
      baseline.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year;scripts/build_transport_demand.py:energy_totals_year
  boundary:
  - variant: change EV/FCEV/ICE mix per investment year
    rung: L0
    note: Edit the per-year dicts sector.land_transport_{electric,fuel_cell,ice}_share;
      they must sum to 1.
  - variant: change drivetrain efficiencies or temperature sensitivity
    rung: L0
    note: transport_*_efficiency and degree-factor/deadband keys.
  - variant: scale total land-transport activity
    rung: L2
    note: No demand-factor key (unlike aviation); multiply in build_transport_demand
      (scripts/build_transport_demand.py) or adjust the energy-totals inputs. adjustments.sector
      cannot scale it because the EV/ICE loads carry time-series p_set (modify_attribute
      only touches static attributes).
  - variant: country-specific mobility profile
    rung: L3
    note: Replace the kfz.csv/pkw.csv of the mobility_profiles dataset (datasets.mobility_profiles,
      or build from BASt zips via rule build_mobility_profiles) with same-format weekly
      counts.
  - variant: truck/bus segmentation or endogenous drivetrain choice
    rung: L5
    note: Needs new demand-splitting logic and components; the pool is a single km-driven
      series per node.
  where:
  - change: km-driven demand, availability and DSM profiles
    anchor: rule build_transport_demand -> scripts/build_transport_demand.py:build_transport_demand
    provenance: rules/build_sector.smk:rule build_transport_demand;scripts/build_transport_demand.py:build_transport_demand
  - change: drivetrain loads (demand side of EV/FCEV/ICE)
    anchor: scripts/prepare_sector_network.py:add_land_transport (add_EVs / add_fuel_cell_cars
      / add_ice_cars)
    provenance: scripts/prepare_sector_network.py:add_land_transport, add_EVs, add_fuel_cell_cars,
      add_ice_cars
  - change: vehicle stock (number cars, fuel efficiency)
    anchor: scripts/build_energy_totals.py:build_transport_data (rule build_energy_totals
      output transport_data.csv)
    provenance: scripts/build_energy_totals.py:build_transport_data;rules/build_sector.smk:rule
      build_energy_totals
  - change: weekly mobility profile source
    anchor: rule build_mobility_profiles / datasets.mobility_profiles
    provenance: rules/build_sector.smk:MOBILITY_PROFILES_DATASET;config/config.default.yaml:mobility_profiles
  data_dependencies:
  - input: JRC-IDEES + eurostat energy balances -> energy_totals.csv ('total road',
      'total rail', 'electricity rail')
    required_for: demand level
    availability: must be built (retrieved archives; Europe only)
  - input: transport_data.csv (number cars, average fuel efficiency per country/year)
    required_for: km conversion and BEV charger power
    availability: must be built (rule build_energy_totals; Swiss data from BFS)
  - input: mobility profiles kfz.csv/pkw.csv (BASt traffic counts)
    required_for: weekly demand shape and plug-in availability
    availability: exists by default (datasets.mobility_profiles archive)
  - input: temp_air_total.nc
    required_for: temperature-corrected efficiencies
    availability: must be built (from cutout)
  demand_dimensions:
    driver: Country final energy of road + non-electric rail (JRC-IDEES/eurostat),
      converted to km driven via fleet average fuel efficiency
    spatial: Population-weighted energy totals and population-downscaled car counts
      per clustered region
    temporal: BASt weekly traffic profile per node time zone; temperature deadband/degree-factor
      corrections on each drivetrain's efficiency
    scenario: Per-investment-year share and efficiency dicts (2020-2050) resolved
      with get(); baseline year via energy.energy_totals_year
---

## pypsa-eur

### Approach

Nodal hourly land-transport demand in units of driven km (100 km), split into 'land transport EV', 'land transport fuel cell' and 'land transport oil' loads via per-investment-year shares, each converted to fuel demand with its own temperature-corrected drivetrain efficiency.

### Mechanism

rule build_transport_demand (scripts/build_transport_demand.py) forms the transport activity pool from population-weighted energy totals ('total road' + 'total rail' - 'electricity rail'), divides by nodal 'average fuel efficiency' (MWh/100km, from build_transport_data in scripts/build_energy_totals.py: JRC-IDEES passenger cars + Swiss BFS vehicle stock, gaps filled by population) and by an ICE temperature correction, and shapes it with the BASt mobility profile (kfz.csv/pkw.csv from the mobility_profiles dataset). add_land_transport in scripts/prepare_sector_network.py reads land_transport_{engine}_share for fuel_cell/electric/ice keyed by investment year (shares must sum to 1, checked by check_land_transport_shares), then add_EVs / add_fuel_cell_cars / add_ice_cars convert km to MWh with transport_electric_efficiency / transport_fuel_cell_efficiency / transport_ice_efficiency, each modulated by get_temp_efficency (deadbands + EV/ICE degree factors). ICE oil demand goes to 'land transport oil' buses (regional or EU per regional_oil_demand) with CO2 accounted on the supply link.

### Not covered

Single lumped vehicle pool (no truck/bus segmentation); German weekly profile applied to all countries (time-zone shifted); no endogenous drivetrain choice; no direct config multiplier for total transport activity (only the engine shares and the underlying energy totals).
