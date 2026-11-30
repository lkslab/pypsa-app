---
id: electric-cooking
title: Induction / electric cooking
summary: 'Switching household and commercial cooking from fuels (gas, oil) to electricity
  (induction/resistive stoves).

  '
when_to_use:
- electric cooking
- induction stoves
- e-cooking transition
- switch cooking from gas to electricity
- cooking electrification scenario
- household cooking demand
- catering energy
- 'pypsa-eur: no cooking carrier or technology exists — cooking is folded into the
  base electricity load and the energy-totals columns ''total residential cooking''
  / ''electricity residential cooking'''
- switch cooking from LPG/gas to electricity
- kerosene to electric stove
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_energy_totals.py:total residential cooking; scripts/build_energy_totals.py:Catering;
      scripts/prepare_sector_network.py:build_heat_demand; scripts/build_co2_totals.py:build_co2_totals;
      scripts/build_swiss_energy_balances.py:electricity residential cooking
  levers:
  - key: energy.energy_totals_year
    effect: Base year of the energy totals holding the (unused) cooking columns and
      of the CO2 baseline that implicitly contains cooking fuel emissions.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year; rules/build_sector.smk:energy_totals_year
  boundary:
  - variant: today's electric cooking in the load
    rung: L0
    note: implicit — inside the base electricity demand; nothing to configure and
      no way to isolate it in results
  - variant: scale future cooking electricity (growth or electrification proxy)
    rung: L1
    note: only as an undifferentiated electricity-load scaling (load.scaling_factor
      or adjustments) — cannot target cooking specifically
  - variant: explicit cooking load with fuel/electric split and switching
    rung: L2
    note: the per-country totals already exist ('total residential cooking', 'electricity
      residential cooking'); the work is coding a load + base-load subtraction in
      prepare_sector_network on top of that data (a cooking intraday profile would
      be new data, L3)
  - variant: induction-stove efficiency credit on electrification
    rung: L5
    note: requires the explicit cooking carve-out above plus appliance-efficiency
      assumptions that exist nowhere in the repo
  - variant: cooking as a flexible/shiftable load
    rung: L5
    note: no cooking load exists to shift; nearest analogues are the BEV DSM and residential
      heat DSM stores
  where:
  - change: where the cooking columns are built (the data an explicit load would use)
    anchor: scripts/build_energy_totals.py (IDEES rows 'Cooking'/'Catering'; Eurostat
      FC_OTH_HH_E_CK)
    provenance: scripts/build_energy_totals.py:Cooking; scripts/build_energy_totals.py:FC_OTH_HH_E_CK
  - change: where an explicit cooking load + electricity subtraction would be coded
    anchor: 'scripts/prepare_sector_network.py::build_heat_demand (template: the electric-heating
      subtraction from the electricity load)'
    provenance: scripts/prepare_sector_network.py:build_heat_demand
  data_dependencies:
  - input: JRC-IDEES residential/tertiary sheets + Eurostat balances (cooking rows)
    required_for: any explicit cooking carve-out
    availability: retrieved by the workflow (rule build_energy_totals inputs); columns
      built but unused
  - input: cooking intraday/seasonal profile
    required_for: hourly cooking load shape
    availability: absent — no cooking profile exists in the repo
---

## pypsa-eur

### Approach

NO cooking TECHNOLOGY exists — there is nothing to build, retire or switch. What the model does have is cooking DATA: build_energy_totals extracts per-country columns "total residential cooking" / "electricity residential cooking" (JRC-IDEES row "Cooking", Eurostat code FC_OTH_HH_E_CK for non-IDEES countries) and "total services cooking" / "electricity services cooking" (IDEES row "Catering"), plus Swiss values from build_swiss_energy_balances. These columns are carried through pop_weighted_energy_totals but are consumed by NO downstream network-building code: prepare_sector_network's build_heat_demand subtracts only electric SPACE and WATER heating from the electricity load — cooking electricity simply remains inside the historical base electricity load (ENTSO-E based) with that load's profile, and today's electric-cooking level is therefore implicitly included. Fuel-based cooking (gas/LPG) never becomes a network demand at all; it survives only in the historical CO2 accounting (build_co2_totals maps "residential non-elec" to the eurostat balance FC_OTH_HH_E), which anchors the carbon budget baseline.

### Mechanism

rule build_energy_totals (cooking columns) -> rule build_population_weighted_energy_totals -> prepare_sector_network, where grep shows no consumer of the cooking columns; the electricity load enters from the electricity workflow network and only electric heating is subtracted in build_heat_demand. See the demand book's cooking-energy-demand carrier card for the full demand-side account.

### Not covered

Everything technological: no stove asset, no cooking carrier or load, no gas-vs-electric cooking competition, no appliance-efficiency gain when electrifying, no cooking load profile (an electrification scenario cannot credit induction efficiency or shift gas demand to electricity via any switch). Non-electric cooking energy is absent from the energy demand entirely — a gas-cooking phase-out changes nothing in the network because the gas was never demanded. There is no equivalent of pypsa-earth's fuel_shares 'to elec' reallocation machinery in this model.
