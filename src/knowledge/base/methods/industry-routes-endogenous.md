---
id: industry-routes-endogenous
title: industry-routes-endogenous — let the model choose how primary steel and cement
  are made
family: sector-coupling
when_to_use:
- green steel, hydrogen DRI versus blast furnace, decided by the model
- natural-gas DRI as a bridge, or carbon capture on blast furnaces
- cement decarbonisation, kiln fuel choice, cement carbon capture
- how much hydrogen, electricity or CO2 storage steel and cement need at least cost
- blast-furnace phase-out at announced retirement dates in a pathway
- relocating iron reduction to regions with cheap hydrogen
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  execution:
  - kind: config
    key: sector.endogenous_sectors
    value:
    - steel
    - cement
    note: the switch, a list (shipped default []). [steel] or [cement] endogenises
      one and keeps the other's exogenous demand. Read by build_industrial_energy_demand_per_node
      (which zeroes the route sectors in the demand file), build_industrial_electricity_profiles
      and compose_network; an exogenous-vs-endogenous pair is a legitimate two-scenario
      study, but the harness then rebuilds the resources per scenario.
  - kind: config
    key: existing_capacities.industry_plants
    value: true
    note: adds today's plants as dated links in the first horizon (shipped default
      false). Acts under myopic or perfect foresight only and is inert overnight;
      set it false for a greenfield route choice.
  - kind: config
    key: existing_capacities.blast_furnace_announced_retirement
    value: true
    note: 'the shipped default: existing blast furnaces retire at their GEM announced
      retirement year; false gives them the 40-year catalogue lifetime. There is no
      delay knob. Acts on the brownfield plants only.'
  - kind: config
    key: sector.hbi_relocation
    value: false
    note: the shipped default, nodal hot briquetted iron. true puts one EU hbi bus,
      so iron is reduced where hydrogen or gas is cheapest and melted at any EAF with
      no transport cost (an upper bound on relocation).
  - kind: invocation
    note: 'config only, no code: the workflow ships the rules, the GEM iron and steel,
      cement and chemicals tracker retrievals (archive only) and the steel and cement
      blocks of add_industry, so a bundle sets the keys and nothing else. Read the
      result off the route links: carriers BOF, gas DRI, H2 DRI, DRI and EAF on the
      "<node> steel" and "<node> hbi" buses, cement heat biomass / waste / gas and
      cement kiln on the cement buses, steel emission CC and cement emission CC for
      the captured CO2; the route split (tonnes per route, the energy it draws) is
      the answer. The material buses are in tonnes, so a statistic summed over all
      buses mixes units; filter by carrier. The clinker ratio is no lever at all (the
      kiln keeps the JRC-IDEES intensities, see cement-routes-endogenous), and the
      iron ore price is not a config key.'
  invalidates:
  - build_industrial_energy_demand_per_node
  - build_industry_plants
  - compose_network
  - solve_network
  budget:
    jobs: 3
    class: hours
  success_metric:
  - name: material-demands-present
    needs: prepared
    check: n.loads.carrier.isin(['steel', 'cement']).any()
    expect: a steel and a cement load per node with primary steel or cement production
      once the switch is on
  - name: routes-built
    needs: solved
    check: n.links.loc[n.links.carrier.isin(['BOF', 'DRI', 'EAF', 'cement kiln']),
      'p_nom_opt'].sum() > 0
    expect: the optimiser built (or kept) route capacity; the carrier split of that
      capacity and its dispatch is the result
---

## pypsa-eur

### What

With sector.endogenous_sectors: [steel, cement] primary steel and cement stop being exogenous energy demands and become material demands in tonnes per node that production routes compete for. Steel: a coal blast furnace (BOF), or direct reduction of iron ore with hydrogen or natural gas (H2 DRI, gas DRI, DRI) followed by an electric arc furnace (EAF), the blast-furnace and gas-DRI CO2 vented or captured (steel emission CC). Cement: a cement heat bus fed by biomass, waste or gas and one cement kiln per node at the country's JRC-IDEES Cement intensities (heat, electricity and process CO2 per tonne of cement, scripts/prepare_sector_network.py:cement_kiln_parameters), the kiln CO2 vented or captured (cement emission CC). Both capture retrofits need industry.process_emissions_cc (default true). The rule rules/build_sector.smk:build_industrial_energy_demand_per_node zeroes the JRC-IDEES sectors Integrated steelworks, DRI + Electric arc and Cement in the demand file, and compose_network builds the routes (scripts/prepare_sector_network.py:add_industry) on the horizon's production. With existing_capacities.industry_plants under myopic or perfect foresight the first horizon also receives today's blast furnaces and gas DRI plants (GEM Global Iron and Steel Tracker), integrated cement plants (GEM cement tracker), Haber-Bosch and grey methanol plants (GEM Global Chemicals Tracker) as dated links, through the horizon-free rule rules/build_sector.smk:build_industry_plants (new grey methanol beyond those plants is extendable only with sector.methanol.grey_methanol, default false, at the same parameters, scripts/prepare_sector_network.py:grey_methanol_attrs). Upstream PyPSA/pypsa-eur#1719; the mechanism cards steel-routes-endogenous and cement-routes-endogenous carry the detail.

### Notes

build_industry_plants runs once, and only with existing_capacities.industry_plants under myopic or perfect foresight (compose_network asks for its output only then); overnight runs have no existing plants and build every route from scratch. With [[industry-heat-endogenous]] on as well, steel and cement leave the temperature bands (the route sectors are zeroed after the band split), so nothing is counted twice; the bands keep the other sectors. Against [[industry-fuel-switching]]: industry.DRI_fraction no longer decides the steel route (the load is Integrated plus DRI production; the key only weights where in a country that load sits), industry.H2_DRI and elec_DRI are dormant, and industry.St_primary_fraction still sizes the primary pool, with the scrap EAF staying an exogenous electricity load. Under [[pathway-myopic]] the existing blast furnaces retire at their announced dates (existing_capacities.blast_furnace_announced_retirement) and the dated cement kilns are the integrated GEM plants at their cement capacity (grinding-only sites have no kiln). Kiln biomass is drawn from the solid biomass buses, so it competes under the biomass limit with every other biomass use (see [[co2-budget]] note (i)); a biomass-fired kiln with capture is a negative-emission option. No clinker or cement trade: a country without a kiln builds one (an NL run builds a kiln for its 2.1 Mt/a of cement in 2040, although the Netherlands has had no kiln since 2019); state it for any country that imports its clinker. The technology-data intensities do not match JRC-IDEES: an all-blast-furnace solution prices coal at 5.34 MWh per tonne of steel (NL 2040: about 10.4 TWh of coal for 1.94 Mt of primary steel, against 1.2 TWh of coal and coke in the exogenous demand), so compare route energy with route energy, not with the exogenous run's coal line. For NL 2040 the switch removes 2.34 TWh of electricity, 1.02 TWh coke, 0.18 TWh coal, 2.05 TWh methane, 0.35 TWh biomass, 1.32 TWh hydrogen and 1.64 Mt of process emissions from the exogenous demand; an all-H2-DRI answer would draw about 4.1 TWh of hydrogen and 3.2 TWh of electricity, while the kilns draw the heat and process CO2 the exogenous Cement demand had. Removing the DRI hydrogen turns the exogenous "H2 for industry" load negative where chlorine is made (a by-product credit, about -1.04 TWh in NL). sector.methanol.meoh_to_oa (default false, same PR) adds methanol-to-olefins/aromatics as a route to the naphtha feedstock and pairs naturally with this method. Any sector.* or industry.* key varied per scenario makes the app rebuild the resources per scenario, which is correct and costs runtime; set these keys in the base config unless the comparison is the study. No route can be switched off by config (the route links are always built together, only the capture links hang on industry.process_emissions_cc): forbidding or capping one (no new blast furnaces, no gas DRI) is a solving.options.custom_extra_functionality hook file the bundle stages through a data change, constraining the route links' capacity on n.model, never an edit of add_industry and never a staged copy of solve_network; under a binding CO2 cap gas DRI without capture limits itself anyway. There is no HBI, scrap or steel import: a "domestic hydrogen DRI versus imported iron" question is answered off the solved endogenous case by the "<node> hbi" bus marginal price, the landed price at which imported iron would displace domestic reduction, a number the results analyst reads after the run. Pair with [[co2-budget]] for the target that prices coal and gas against hydrogen and capture, and [[h2-network-expansion]] when the DRI hydrogen has to travel.
