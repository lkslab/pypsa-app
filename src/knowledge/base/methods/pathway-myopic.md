---
id: pathway-myopic
title: myopic pathway — sequential horizons with capacity carry-over
family: foresight-and-pathways
when_to_use:
- pathway to 2050 via 2030/2040 milestones
- when must capacity be built, not just how much
- what retires and what carries over
- myopic vs overnight results
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  execution:
  - kind: config
    key: foresight
    value: myopic
    note: 'no separate myopic rule set at a6c45e5 (the streamlined workflow, #1838):
      rules/compose.smk chains compose_network per horizon — add_existing_baseyear
      seeds the first horizon, later horizons read the previous solved network (input
      network_previous) and apply add_brownfield inside compose_network; solve_network
      then solves solved_{horizon}.nc in sequence. Rebased on a6c45e5 2026-09-10,
      not yet re-run.

      '
  - kind: config
    key: planning_horizons
    value:
    - 2030
    - 2050
    note: 'top-level list at a6c45e5 (the old scenario.planning_horizons wildcard
      is gone); two horizons keep the job count inside the budget gate; the harness
      fans the profile''s target templates out per horizon.

      '
  - kind: invocation
    note: 'no target changes needed — the baseline profile''s prepared and solved
      templates carry {planning_horizons} and render one composed_/solved_ head per
      horizon; artifacts land per horizon automatically.

      '
  invalidates:
  - compose_network
  - solve_network
  budget:
    jobs: 21
    class: hour
  success_metric:
  - name: two-horizons-solved
    needs: solved
    check: len([h for h in ns if h]) == 2
    expect: one solved network per planning horizon (2030 and 2050)
  - name: cohort-carried
    needs: solved
    check: ((n.generators.build_year == 2030) & ~n.generators.p_nom_extendable).any()
      or ((n.links.build_year == 2030) & ~n.links.p_nom_extendable).any()
    expect: '2030-built assets present in the 2050 network as fixed (non-extendable)
      capacity — the brownfield hand-over happened

      '
  - name: transmission-locked
    needs: solved
    check: (ns[2050].lines.s_nom_min >= ns[2030].lines.s_nom_opt - 1e-3).all()
    expect: '2030''s optimised line capacity is 2050''s floor — grid expansion is
      irreversible along the pathway

      '
---

## pypsa-eur

### What

Capacity expansion with limited foresight: solve horizon t, carry its optimised capacities into t+1 as fixed assets (p_nom = p_nom_opt, extendable off), retire by build_year + lifetime, lock transmission (s_nom_min = prior s_nom_opt), then solve t+1 with its own cost year. The first horizon seeds the real pre-existing stock (add_existing_baseyear age cohorts); later horizons inherit through add_brownfield. Answers WHEN capacity gets built and what retires, not just the end-state mix.

### Notes

Substrate: [[existing-fleet]] ingestion feeds the baseyear cohorts. Earth caveat (negative knowledge): add_heating_capacities_installed_before_ baseyear is defined but its call is commented out in add_existing_baseyear's __main__ — the earth pathway carries POWER cohorts only; do not promise heating-stock aging on earth. Cost files are per horizon (retrieve_ rules are deny-gated): eur pre-caches data/costs/archive/v0.14.0/costs_{2025..2050 in 5y steps}.csv — any such milestone is a legal horizon; earth has resources/mexico-power/costs_2050.csv only (ceremonies 2026-08-01/04). Each horizon solves with its OWN cost year; only add_existing_baseyear values existing stock at first-horizon costs. Perfect-foresight counterpart: [[pathway-perfect]]. Eur exception to the fixed carry-over: with [[industry-heat-endogenous]] on, add_brownfield keeps the inherited industry_heat band links at their built capacity but sets their p_min_pu to 0, so a band demand that falls in a later horizon never collides with the min_part_load floor; every other carried cohort keeps its operating limits. Eur industry plants: with existing_capacities.industry_plants (default false), the first horizon also seeds the existing industry fleet. The horizon-free rule rules/build_sector.smk:build_industry_plants locates the operating blast furnaces and gas DRI units of the GEM Global Iron and Steel Tracker, the ammonia and fossil methanol plants of the GEM Global Chemicals Tracker and the integrated plants of the GEM cement tracker, and scripts/add_existing_baseyear.py:add_existing_industry adds them as dated non-extendable links grouped by existing_capacities.grouping_years_industry: cement kilns and gas DRI and BOF only for the sectors listed in sector.endogenous_sectors ([[industry-routes-endogenous]]), Haber-Bosch with sector.ammonia, and grey methanol always. Blast furnaces retire at their announced retirement year with existing_capacities.blast_furnace_announced_retirement (true, the default), else at the catalogue lifetime, so the BOF phase-out is the tracker announcement the study states, not a model outcome; cement capacities are GEM nominal capacities, above actual production.
