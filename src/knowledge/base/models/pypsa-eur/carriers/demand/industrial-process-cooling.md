---
out_of_box:
  provenance: 'scripts/build_industry_sector_ratios.py:Chemicals: Process cooling
    - Electric; scripts/build_industry_sector_ratios.py:Food: Electric cooling; scripts/prepare_sector_network.py:industry
    electricity'
levers:
- key: sector.industry
  effect: On/off for the industry demand block that contains the (embedded) cooling
    electricity.
  default: 'true'
  provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:add_industry
- key: industry.sector_ratios_fraction_future
  effect: Moves country ratios toward the fully electrified best-in-class ratios —
    implicitly re-scales the electricity (incl. cooling) intensity per tonne.
  default: 0.0 (2020) rising to 1.0 (2050)
  provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
boundary:
- variant: scale cooling intensity of a sector
  rung: L2
  note: edit the cooling end-use terms in the relevant sector function of build_industry_sector_ratios
    (the JRC-IDEES rows are already isolated there).
- variant: carry cooling as its own carrier row through the pipeline
  rung: L3
  note: 'Add a ''cooling'' entry to the carrier index in build_industry_sector_ratios
    and stop summing the cooling end-uses into elec — the data (JRC-IDEES end-use
    rows) already exists in the inputs, so this is mostly re-plumbing plus a new column
    downstream.

    '
- variant: distinct 'industry cooling' load in the network
  rung: L4
  note: new column must survive build_industrial_energy_demand_per_node (incl. the
    endogenous block copy-over) and get a Load in add_industry.
- variant: endogenous chiller choice (electric vs absorption from waste heat) or flexible
    cold storage
  rung: L5
  note: needs cold buses + supply links (the add_heat pattern in prepare_sector_network
    is the nearest template); nothing to copy exists.
where:
- change: cooling end-use terms per sector
  anchor: chemicals_industry / food_beverages_tobacco / other_industrial_sectors in
    build_industry_sector_ratios
  provenance: scripts/build_industry_sector_ratios.py:chemicals_industry; scripts/build_industry_sector_ratios.py:food_beverages_tobacco
- change: carrier plumbing for a new cooling column
  anchor: rule build_industrial_energy_demand_per_node (rename_sectors, endogenous
    copy-over list)
  provenance: scripts/build_industrial_energy_demand_per_node.py:rename_sectors; rules/build_sector.smk:rule
    build_industrial_energy_demand_per_node
- change: network load
  anchor: add_industry in prepare_sector_network
  provenance: scripts/prepare_sector_network.py:add_industry
data_dependencies:
- input: JRC-IDEES per-sector end-use sheets (contain the process-cooling rows)
  required_for: any cooling split — the data already flows through build_industry_sector_ratios
  availability: must be built (retrieved); EU-focused
- input: chiller/absorption technology costs
  required_for: endogenous cooling supply
  availability: region-dependent — check technology-data before assuming rows exist
demand_dimensions:
  driver: kt/a production per sector x JRC-IDEES cooling end-use intensity, folded
    into MWh_elec/t
  spatial: inherits industry electricity distribution (Hotmaps/GEM keys per sector)
  temporal: flat — annual/nhours constant p_set, no weather dependence
  scenario: via sector_ratios_fraction_future interpolation and production scenarios
    per planning horizon
---

## Approach

Not covered as a distinct model object — but, unlike pypsa-earth, cooling is explicitly visible in the demand derivation. build_industry_sector_ratios reads JRC-IDEES end-use rows such as "Chemicals: Process cooling - Electric" and "Food: Process cooling and refrigeration" (electrified at the "Food: Electric cooling" efficiency) and folds them into the per-sector "elec" ratio. In the network the result is indistinguishable inside the flat "industry electricity" load.

## Mechanism

Per-sector functions (chemicals_industry, food_beverages_tobacco, other_industrial_sectors) sum cooling end-uses into df.loc["elec"]; build_industrial_energy_demand_per_node multiplies ratios by nodal production; prepare_sector_network.add_industry attaches "industry electricity". There is no temperature resolution of industrial heat or cold anywhere in the chain.

## Not covered

No separate cooling carrier/load, no chiller technology choice, no cold storage or pre-cooling flexibility, no ambient-dependent COP. The cooling quantities exist mid-pipeline but are summed away before the network sees them.
