---
id: hydrogen-grid
title: Hydrogen grid
question: Where does a hydrogen backbone pay off, which gas pipelines should be repurposed
  and which built new, how much cavern storage does the system need, and when is importing
  hydrogen cheaper than making it — the question gas and hydrogen network operators,
  regulators and hydrogen-valley planners ask for the 2030s and 2040s.
when_to_use:
- hydrogen backbone / hydrogen network plan
- repurpose gas pipelines for hydrogen
- where should electrolysers and hydrogen storage sit
- hydrogen imports versus domestic production
- hydrogen demand and supply by region
- gas network decline and stranded pipelines
models:
- model: pypsa-eur
  methods:
  - id: h2-network-expansion
    role: the network keys — candidate pipelines, retrofit candidates tied to the
      gas grid, cavern storage, import entry points — and which of them a scenario
      may vary
  - id: co2-budget
    role: the emissions target that prices hydrogen into the system; without a binding
      cap the backbone is not worth building
  - id: existing-fleet
    role: the gas plants and pipes that stand today — the capacity the hydrogen system
      competes with and repurposes
  - id: pathway-myopic
    role: when the backbone is needed, not only whether — horizons with capacity carry-over
      so a 2030 retrofit is still there in 2040
  - id: industry-routes-endogenous
    role: 'hydrogen for steel as a model choice: H2 DRI against gas DRI and the blast
      furnace, so the DRI hydrogen the backbone serves is an outcome rather than the
      DRI_fraction ramp'
  - id: shipping-fuel-endogenous
    role: hydrogen for shipping as a model choice against oil, methanol and LNG, when
      the study lists hydrogen in sector.shipping_endogenous
  defaults:
  - aspect: sector-coupling
    is: every sector on, including the hydrogen demand of industry, shipping and transport,
      and H2_network true — the shipped config already builds a backbone
    note: 'the counterfactual is H2_network false in a scenario, never a power-only
      run: with sector.enabled false there is no hydrogen in the model at all'
  - aspect: imports-off
    is: sector.imports.enable false — no hydrogen imports unless the study turns them
      on
    note: an import scenario names the price (sector.imports.price.H2, 74 EUR/MWh
      shipped) and the cap (sector.imports.limit, TWh/a) as settled assumptions; enable
      also opens NH3, methanol, gas and oil imports at their shipped prices, since
      a deep-merged config cannot drop a price key, so a hydrogen-only import case
      prices the others out (a very high sector.imports.price for each) and says so
  - aspect: industry-routes
    is: exogenous (steel not in sector.endogenous_sectors) — the DRI hydrogen follows
      the industry.DRI_fraction ramp
    note: with the routes on the steel hydrogen is endogenous and DRI_fraction is
      dormant for primary steel; the study says which it assumes
  - aspect: shipping-fuel
    is: fixed shares (sector.shipping_endogenous [], no hydrogen ships in the shipped
      shares)
    note: endogenous shipping leaves hydrogen at its share (0 by default) unless hydrogen
      is listed in sector.shipping_endogenous
  - aspect: industry-load-profiles
    is: flat (industry.temporal_electricity_industry_load false)
    note: the hourly FfE industry electricity shape is method industry-load-profiles
  plots:
  - id: network_map
    role: the backbone on the map — pipeline capacity per corridor, storage per node
  - id: capacity_mix
    role: electrolysis, storage and import capacity per scenario
  - id: compare_system_cost
    role: backbone vs no backbone, repurposed vs new-build, import vs domestic
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
---

## pypsa-eur

### Approach

The hydrogen grid is a built-in expansion problem in the sector-coupled default: scripts/prepare_sector_network.py:add_h2_gas_infrastructure lays an extendable "H2 pipeline" candidate along every clustered corridor (AC, DC and gas) and, with H2_retrofit on, a retrofit candidate on every existing gas pipe bounded by the pipe's capacity and tied to the gas grid by scripts/solve_network.py:add_pipe_retrofit_constraint, so repurposing takes capacity out of the gas system. Electrolysers, fuel cells, H2 turbines and SMR sit at every node, caverns where rules/build_sector.smk:build_salt_cavern_potentials finds them, imports at the gas entry points at a configured price and cap. The demand the backbone serves is what the other sectors make of hydrogen — industry (DRI, ammonia, refining), fuel synthesis, shipping, heavy transport, re-electrification — fixed loads by default, but two of them can be made endogenous demand channels: with industry-routes-endogenous the H2 DRI reduction link competes with gas DRI and the blast furnace for primary steel, and with shipping-fuel-endogenous (hydrogen in sector.shipping_endogenous) shipping hydrogen competes with oil, methanol and LNG, so the hydrogen they take is found, not set. The study scope is sector-coupled by nature, and the h2-network-expansion method settles the network keys: the backbone pair (H2_network on/off), repurposing (H2_retrofit), imports (sector.imports). The emissions target is what makes hydrogen worth moving (co2-budget); the gas fleet it competes with comes from existing-fleet; the timing of the backbone from pathway-myopic. The carrier cards hydrogen-pipelines, hydrogen-pipeline-retrofitting, hydrogen-storage-salt-caverns, electrolysers, green-energy-imports and natural-gas-pipelines carry the levers and their ladder. Results are read off n.links by carrier (H2 pipeline, H2 pipeline retrofitted: p_nom_opt per corridor), n.stores (H2 Store) and the import Generators; the network map is the natural chart.

### Trade-offs

- corridors exist only between clusters, so the siting answer dies with the cluster count — a backbone question pins spatial_resolution high enough to separate the corridors it is about and pays in solve time, and results are not comparable across counts
- hydrogen demand is what the other sectors ask for: narrowing the sector scope to save compute (no industry, no shipping) removes the demand the backbone would serve, so a hydrogen study keeps the coupled default and spends elsewhere (temporal resolution, fewer scenarios)
- imports vs domestic is a price assumption the model cannot test — sector.imports.price is set, not found — so the robust study runs the import price as a scenario dimension rather than one value

### Limitations

- no named corridor: candidates follow the clustered topology, so "the Dutch-German backbone" is whichever clustered links connect those regions, never a specific pipeline project
- repurposing is conservative by construction — one retrofit candidate per gas pipe at a fixed 0.6 capacity ratio, no new compression, no partial repurposing of a parallel string; and H2_retrofit without gas_network silently gives retrofit capacity away for free (no decommissioning constraint)
- SciGRID_gas and the GEM gas tracker are downloaded whenever sector.enabled is true, gas_network on or off; the gas grid is the clustered IGGIELGN dataset, not an operator's own
- cavern storage only where the salt-cavern atlas lists a site above 2 TWh; no depleted-field or lined-rock storage, no tank-vs-cavern siting below the cluster
- a one-country run closes the border for everything the study does not import: no electricity interconnector, and biomass, CO2 storage and the biomass limit are the country's own, so a small country's exogenous industrial biomass demand can exceed its potential and the run is infeasible by construction (NL 2040: 16 TWh/a against 3.5 TWh/a, both scenarios, imports on or off); a single-country hydrogen study turns on industry-heat-endogenous (the exogenous biomass load becomes band heat the model supplies under the limit, and hydrogen firing joins the 200-500 and 500+ °C menus as a new hydrogen demand channel at a placeholder cost), or sector.solid_biomass_import, or widens countries to the neighbours, and says which
