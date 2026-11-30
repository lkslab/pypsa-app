---
id: multi-scenario
title: multi-scenario — variant fan-out with harmonised collection
family: uncertainty-and-robustness
when_to_use:
- compare scenario variants of one system in a single run
- multi-scenario study with shared summary tables
- what-if comparison across parameter settings
- pull the same quantities from several solved networks
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  execution:
  - kind: config
    key: run.scenarios.enable
    value: true
    note: 'flips RDIR to {run}/ and activates per-run config overrides (scripts/_helpers.py:get_scenarios,
      rules/common.smk:config_provider).

      '
  - kind: config
    key: run.name
    value:
    - co2-tight
    - co2-ref
    - co2-loose
    note: 'the literal scenario-name list — one results/<name>/ tree per variant;
      never "all" (target rendering fans out over THIS list).

      '
  - kind: config
    key: run.shared_resources
    value:
      policy: base
      exclude:
      - costs_
    note: 'share the pre-compose_network chain ONCE across runs. costs_ must be excluded:
      producer is run-scoped but consumers resolve the horizon before the sharing
      decision (asymmetry verified 2026-08-02).

      '
  - kind: data
    target: config/scenarios.yaml
    do: 'author one top-level key per run.name entry carrying that variant''s config
      overrides (test: co2_budget.2050 = 0.0 / 0.05 / 0.2). Overrides must hit keys
      consumed at compose_network or LATER — upstream keys live in the shared chain
      and would be silently dead.

      '
  - kind: config
    key: zygon_collect
    value:
      networks:
      - results/co2-tight/networks/solved_2050.nc
      - results/co2-ref/networks/solved_2050.nc
      - results/co2-loose/networks/solved_2050.nc
      labels:
      - co2-tight
      - co2-ref
      - co2-loose
      quantities:
      - system_cost
      - capacity_by_carrier
      hooks: zygon_hooks.py
    note: 'explicit solved-network paths (must equal rule-producible paths — a wrong
      path is a loud MissingInputException at the post-apply dry-run).

      '
  - kind: data
    target: zygon_hooks.py
    do: 'define one pure function per quantities entry, `def <q>(n)` returning a pandas
      Series (any index), a tidy DataFrame with a `value` column, or a number. Test:
      system_cost = n.objective; capacity_by_carrier = n.generators.groupby("carrier").p_nom_opt.sum().

      '
  - kind: payload
    note: 'rules/zygon_collect.smk + scripts/zygon_collect.py; ships the zygon_collect:
      config.yaml fragment, staged into the submission directory and included through
      custom_rules. Rebased on a6c45e5 (2026-09-10), not yet re-run against an a6c45e5
      install.

      '
  - kind: invocation
    note: 'extra_targets + verify_networks (stage: collected) for results/zygon_collect/{zygon_collect.quantities}.csv.
      Variant networks need no entries — the profile''s {run.name} templates fan out
      natively.

      '
  invalidates:
  - compose_network
  - solve_network
  - zygon_collect
  budget:
    jobs: 130
    class: hours
  success_metric:
  - name: three-variants
    needs: solved
    check: len({v for df in collected.values() for v in df['network']}) == 3
    expect: the collection harmonised exactly three variant networks (labels read
      from the run's own output, not assumed)
  - name: variant-parameter-landed
    needs: solved
    check: len({round(float(nv[k].global_constraints.constant['CO2Limit'])) for k
      in set(collected['system_cost']['network'])}) == 3
    expect: the per-scenario co2_budget override reached each solve — three distinct
      CO2Limit constants
  - name: cost-ordering
    needs: solved
    check: nv['co2-tight'].objective > nv['co2-ref'].objective >= nv['co2-loose'].objective
      and nv['co2-tight'].objective > nv['co2-loose'].objective
    expect: tighter carbon budget costs more — monotone objectives across the variant
      set
  - name: collect-complete
    needs: solved
    check: set(collected) == {'system_cost', 'capacity_by_carrier'} and all({'network',
      'value'} <= set(df.columns) for df in collected.values())
    expect: one long-format CSV per declared quantity, each carrying network + value
      columns
  - name: collect-coverage
    needs: solved
    check: len({frozenset(df['network']) for df in collected.values()}) == 1 and {v
      for df in collected.values() for v in df['network']} <= set(nv)
    expect: every quantity covers the SAME variant set, and each collected label resolves
      to a solved variant artifact
  - name: collect-consistency
    needs: solved
    check: all(abs(float(collected['system_cost'].set_index('network') ['value'][k])
      - float(nv[k].objective)) <= 1e-6 * abs(float(nv[k].objective)) for k in set(collected['system_cost']['network']))
    expect: collected system_cost equals each variant network's objective — the CSVs
      are the networks' numbers
---

## pypsa-eur

### What

Optimise N variants of one system that differ by declared parameters, then HARMONISE: one collection rule applies agent-chosen extraction functions (a hooks module, one function per quantity) to every listed network and concatenates them into shared long-format CSVs (results/zygon_collect/<quantity>.csv: a `network` label column, the hook's index columns, `value`). Collection input is an explicit path list, so it composes with networks other methods produce (e.g. myopic horizons). Eur variants ride the native run.scenarios mechanism; earth ships a declarative prepared-network modifier. NOTE (2026-09-11): the pypsa-app consultant fans a study's scenarios out as one run per scenario itself (one folded config each, never run.scenarios), so do not combine this method with the app's scenarios key; it is for a single-workflow fan-out with harmonised collection only.

### Notes

NOTHING here is fixed to carbon budgets: the co2-tight/ref/loose labels, the varied parameter and the two quantities are the VERIFICATION INSTANTIATION (as line_scaling is for [[redispatch]]) — a real problem picks its own. The mechanism metrics read labels back out of the run's own collection. Metrics get `nv` ({variant -> Network}, from stage-<variant>-- artifact naming; `--` is RESERVED) and `collected` ({quantity -> DataFrame}). The hooks module is the agent's one code surface; the collect rule hard-errors on a missing function, bad shape, or columns differing across networks. Eur: overrides upstream of add_electricity are silently dead under shared policy "base". Earth: variants must be expressible as prepared-network edits. Figures: compare_scenarios.
