rule prepare_two_route_steel_network:
    input:
        network=resources("networks/composed_{horizon}.nc")
    output:
        network=resources("networks/two_route_composed_{horizon}.nc")
    params:
        mode="two_route"
    script:
        "../scripts/prepare_steel_counterfactual.py"

rule solve_two_route_steel_network:
    input:
        code_dependencies=code_dependencies("scripts/solve_network.py", "scripts/_benchmark.py"),
        network=resources("networks/two_route_composed_{horizon}.nc"),
        custom_extra_functionality=input_custom_extra_functionality,
        agg_p_nom_limits=input_agg_p_nom_limits,
    output:
        network=RESULTS + "networks/two_route_solved_{horizon}.nc",
        model=[],
    log:
        solver=normpath(RESULTS + "logs/solve_two_route/solver_{horizon}.log"),
        memory=RESULTS + "logs/solve_two_route/memory_{horizon}.log",
        python=RESULTS + "logs/solve_two_route/python_{horizon}.log",
    threads: solver_threads
    resources:
        mem_mb=config_provider("solving", "mem_mb"),
        runtime=config_provider("solving", "runtime", default="6h"),
    params:
        solving=config_provider("solving"),
        foresight=config_provider("foresight"),
        planning_horizons=config_provider("planning_horizons"),
        electricity=config_provider("electricity"),
        sector=config_provider("sector"),
        horizon="{horizon}",
        co2_sequestration_potential=config_provider("sector", "co2_sequestration_potential"),
        solar_capacity_per_sqkm=solar_capacity_per_sqkm_provider,
    script:
        scripts("solve_network.py")

rule prepare_hbi_perturbation_network:
    input:
        network=resources("networks/composed_{horizon}.nc"),
        domestic=RESULTS + "networks/two_route_solved_{horizon}.nc",
    output:
        network=resources("networks/hbi_perturbation_composed_{horizon}.nc")
    params:
        mode="hbi_perturbation",
        perturbation_share=0.001,
    script:
        "../scripts/prepare_steel_counterfactual.py"

rule solve_hbi_perturbation_network:
    input:
        code_dependencies=code_dependencies("scripts/solve_network.py", "scripts/_benchmark.py"),
        network=resources("networks/hbi_perturbation_composed_{horizon}.nc"),
        custom_extra_functionality=input_custom_extra_functionality,
        agg_p_nom_limits=input_agg_p_nom_limits,
    output:
        network=RESULTS + "networks/hbi_perturbation_solved_{horizon}.nc",
        model=[],
    log:
        solver=normpath(RESULTS + "logs/solve_hbi_perturbation/solver_{horizon}.log"),
        memory=RESULTS + "logs/solve_hbi_perturbation/memory_{horizon}.log",
        python=RESULTS + "logs/solve_hbi_perturbation/python_{horizon}.log",
    threads: solver_threads
    resources:
        mem_mb=config_provider("solving", "mem_mb"),
        runtime=config_provider("solving", "runtime", default="6h"),
    params:
        solving=config_provider("solving"),
        foresight=config_provider("foresight"),
        planning_horizons=config_provider("planning_horizons"),
        electricity=config_provider("electricity"),
        sector=config_provider("sector"),
        horizon="{horizon}",
        co2_sequestration_potential=config_provider("sector", "co2_sequestration_potential"),
        solar_capacity_per_sqkm=solar_capacity_per_sqkm_provider,
    script:
        scripts("solve_network.py")

rule report_steel_hbi_break_even:
    input:
        domestic=RESULTS + "networks/two_route_solved_{horizon}.nc",
        perturbed=RESULTS + "networks/hbi_perturbation_solved_{horizon}.nc",
        production=resources("industrial_production_{horizon}.csv"),
    output:
        report=RESULTS + "csvs/steel_hbi_break_even_{horizon}.csv"
    params:
        scenario="{run}"
    script:
        "../scripts/report_steel_hbi_break_even.py"
