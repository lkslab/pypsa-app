---
id: smart-ev-chargers
title: Smart EV chargers (managed / flexible charging)
summary: 'Shifting electric-vehicle charging in time within plug-in availability and
  battery limits — charging as a demand-side flexibility resource rather than a fixed
  load.

  '
when_to_use:
- smart charging / managed charging
- flexible EV charging
- EV demand-side management / EV DSM
- shift EV charging to solar hours
- uncontrolled vs controlled charging comparison
- EV plug-in availability profile
- minimum state of charge for departure
- 'pypsa-eur carrier names: BEV charger, EV battery (Store), land transport EV'
- smart charging / managed charging of EVs
- EV demand-side management / DSM
- shift EV charging to solar hours / off-peak
- flexible EV load
- controlled charging, charging flexibility
- 'known in pypsa-eur as: BEV charger'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_EVs; scripts/build_transport_demand.py:bev_availability_profile;
      scripts/build_transport_demand.py:bev_dsm_profile; scripts/prepare_sector_network.py:insert_electricity_distribution_grid
  levers:
  - key: sector.bev_dsm
    effect: 'Master switch: true adds the EV battery Store (charging becomes shiftable);
      false = uncontrolled charging that must follow the driving profile within plug-in
      availability. Also gates V2G.'
    default: 'true'
    provenance: config/config.default.yaml:bev_dsm; scripts/prepare_sector_network.py:add_EVs
  - key: sector.bev_dsm_availability
    effect: Fraction of the EV fleet participating in DSM — scales the Store energy
      AND the V2G power.
    default: '0.5'
    provenance: config/config.default.yaml:bev_dsm_availability; scripts/prepare_sector_network.py:add_EVs
  - key: sector.bev_energy
    effect: Battery energy per car in MWh (0.05 = 50 kWh); scales the aggregate Store
      e_nom.
    default: '0.05'
    provenance: config/config.default.yaml:bev_energy; scripts/prepare_sector_network.py:add_EVs
  - key: sector.bev_charge_rate
    effect: Charger power per car in MW (11 kW) — the power bound on shifting.
    default: '0.011'
    provenance: config/config.default.yaml:bev_charge_rate; scripts/prepare_sector_network.py:add_EVs
  - key: sector.bev_charge_efficiency
    effect: Charger Link efficiency (losses on every shifted MWh).
    default: '0.9'
    provenance: config/config.default.yaml:bev_charge_efficiency; scripts/prepare_sector_network.py:add_EVs
  - key: sector.bev_avail_max
    effect: Plug-in availability when traffic is at its weekly minimum (night); with
      bev_avail_mean anchors the linear traffic-to-availability scaling.
    default: '0.95'
    provenance: config/config.default.yaml:bev_avail_max; scripts/build_transport_demand.py:bev_availability_profile
  - key: sector.bev_avail_mean
    effect: Mean plug-in availability; lowering it (relative to max) deepens the daytime
      availability dip — too low turns weekly-peak-traffic availability negative (warned,
      can cause infeasibility).
    default: '0.8'
    provenance: config/config.default.yaml:bev_avail_mean; scripts/build_transport_demand.py:bev_availability_profile
  - key: sector.bev_dsm_restriction_value
    effect: Minimum state of charge (fraction of e_nom) that must be reached at the
      daily restriction hour — the commuter departure guarantee.
    default: '0.8'
    provenance: config/config.default.yaml:bev_dsm_restriction_value; scripts/build_transport_demand.py:bev_dsm_profile
  - key: sector.bev_dsm_restriction_time
    effect: Hour of day (UTC-based weekly profile) at which the minimum SOC binds,
      every day.
    default: '7'
    provenance: config/config.default.yaml:bev_dsm_restriction_time; scripts/build_transport_demand.py:bev_dsm_profile
  - key: sector.land_transport_electric_share
    effect: Sizes the whole resource — Store, charger and load all scale with the
      EV share (zero share = no smart charging at all).
    default: '{2020: 0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85,
      2050: 1}'
    provenance: config/config.default.yaml:land_transport_electric_share; scripts/prepare_sector_network.py:add_land_transport
  boundary:
  - variant: smart charging on (default)
    rung: L0
    note: 'sector.bev_dsm: true is the default; needs electric share > 0 to have any
      effect'
  - variant: uncontrolled-charging counterfactual
    rung: L0
    note: 'sector.bev_dsm: false (also silently disables V2G — the v2g branch is nested
      inside the bev_dsm block)'
  - variant: more/less flexible fleet (participation, battery size, SOC rule, availability)
    rung: L1
    note: bev_dsm_availability, bev_energy, bev_avail_max/mean, bev_dsm_restriction_value/time
      are all config
  - variant: no departure-SOC restriction (fully free shifting)
    rung: L1
    note: 'bev_dsm_restriction_value: 0 zeroes the e_min_pu profile'
  - variant: different weekly plug-in availability shape (e.g. workplace charging)
    rung: L2
    note: the shape is derived from traffic counts in bev_availability_profile (rule
      build_transport_demand); change the computation there, or swap the pkw.csv input
      (L3)
  - variant: priced charger infrastructure / extendable charger capacity
    rung: L2
    note: edit the BEV charger n.add in add_EVs (p_nom_extendable, capital_cost);
      no cost row exists (L3 for data)
  - variant: country-specific measured availability profiles
    rung: L3
    note: replace the traffic_data_Pkw input (rules/build_sector.smk, BASt pkw.csv)
      with local weekly counts in the same day-hour format
  - variant: charging tariffs, per-charger investment choice, user opt-out behaviour
    rung: L5
    note: the aggregate Store/Link representation has no per-charger or behavioural
      granularity; bespoke components/constraints needed
  where:
  - change: Store creation (e_nom sizing, e_min_pu DSM profile) and charger p_max_pu
      wiring
    anchor: scripts/prepare_sector_network.py::add_EVs (bev_dsm block)
    provenance: scripts/prepare_sector_network.py:add_EVs
  - change: availability profile construction (traffic -> plug-in share scaling)
    anchor: scripts/build_transport_demand.py::bev_availability_profile (rule build_transport_demand)
    provenance: scripts/build_transport_demand.py:bev_availability_profile; rules/build_sector.smk:build_transport_demand
  - change: daily minimum-SOC profile
    anchor: scripts/build_transport_demand.py::bev_dsm_profile
    provenance: scripts/build_transport_demand.py:bev_dsm_profile
  - change: weekly passenger-car traffic input
    anchor: rule build_transport_demand input traffic_data_Pkw (BASt pkw.csv from
      rule build_mobility_profiles)
    provenance: rules/build_sector.smk:traffic_data_Pkw; scripts/build_mobility_profiles.py:pkw
  data_dependencies:
  - input: BASt pkw.csv weekly passenger-car counts
    required_for: plug-in availability profile (charger p_max_pu)
    availability: retrieved or built by the workflow (rule build_mobility_profiles);
      German data applied Europe-wide
  - input: transport_data.csv 'number cars'
    required_for: Store and charger sizing
    availability: must be built (rules build_energy_totals -> build_transport_demand);
      JRC-IDEES + Swiss BFS
  - input: dsm_profile.csv
    required_for: the e_min_pu departure guarantee
    availability: must be built (rule build_transport_demand); generated from config
      values, no external data
---

## pypsa-eur

### Approach

Covered and ON by default (sector.bev_dsm: true), active whenever the EV share > 0. In add_EVs the driving demand is a fixed Load on the "EV battery" bus, but with bev_dsm an aggregate Store is added on the same bus: e_nom = number of cars x bev_energy (0.05 MWh = 50 kWh per car) x bev_dsm_availability (0.5, the fraction of the fleet participating) x electric share, cyclic over the year. The optimiser is free to time the "BEV charger" Link (p_nom = cars x 0.011 MW x share, efficiency 0.9) within its p_max_pu availability profile — built by bev_availability_profile in rule build_transport_demand from German BASt passenger-car counts (pkw.csv), linearly scaled so availability is bev_avail_max (0.95) when traffic is lowest and bev_avail_mean (0.8) on average, i.e. most cars are plugged in at night. A departure guarantee comes from bev_dsm_profile: the Store's e_min_pu forces state of charge >= bev_dsm_restriction_value (0.8) at hour bev_dsm_restriction_time (7 = 7am UTC+shift) every day. With bev_dsm: false the Store is absent and charging must instantaneously track driving demand within availability — the "uncontrolled" counterfactual. V2G (discharge back to grid) is a separate switch layered on the same Store — see the vehicle-to-grid carrier card.

### Mechanism

rule build_transport_demand (scripts/build_transport_demand.py: bev_availability_profile and bev_dsm_profile) -> avail_profile.csv and dsm_profile.csv; rule compose_network -> add_land_transport -> add_EVs consumes them: avail_profile as p_max_pu of the BEV charger Link, dsm_profile as e_min_pu of the EV battery Store (only if options["bev_dsm"]). insert_electricity_distribution_grid re-points the charger's bus0 to the low voltage bus.

### Not covered

Charger hardware is not an investment: p_nom is fixed and free (lifetime=1, no capital_cost, not extendable) — "smart" vs "dumb" is purely the presence of the Store, not a charger technology choice. One aggregate fleet battery per node — no per-vehicle or per-charger granularity, no home/work/public segmentation, no charging tariffs or user-behaviour response. The availability and DSM profiles are a single German weekly pattern applied to every country (only shifted by time zone). The DSM restriction is one SOC value at one hour of day, every day of the week. No losses or degradation cost on shifting.
