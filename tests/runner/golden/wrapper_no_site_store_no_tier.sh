#!/bin/bash
CTL=/work/p/.pypsa-app/runs/job-1
echo $$ > "$CTL/pid"
( while kill -0 "$$" 2>/dev/null; do touch "$CTL/heartbeat"; sleep 5; done ) </dev/null >/dev/null 2>&1 &
HEARTBEAT_PID=$!
ORIG_PYTHONPATH="${PYTHONPATH:-}"
export PYTHONPATH="$CTL/plugin${PYTHONPATH:+:$PYTHONPATH}"
if ! /opt/pixi install >> "$CTL/stdout.log" 2>&1; then
    printf '%s\n' 'pixi install failed for the workflow environment (see the run log)' > "$CTL/reason"
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    echo 1 > "$CTL/exitcode"
    exit 1
fi
if ! /opt/pixi run --no-install python -c "import snakemake_logger_plugin_pypsa_app" >> "$CTL/stdout.log" 2>&1; then
    printf '%s\n' 'the pypsa-app Snakemake logger plugin could not be loaded in the workflow environment; Snakemake 9 or newer on Python 3.12 or newer is required (see the run log)' > "$CTL/reason"
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    echo 1 > "$CTL/exitcode"
    exit 1
fi
CACHE_ARGS=()
LOGGER_ARGS=(
    --logger pypsa-app --logger-pypsa-app-events "$CTL/events.jsonl"
)
/opt/pixi run --no-install snakemake --unlock --configfile cfg.yaml >> "$CTL/stdout.log" 2>&1 || true
/opt/pixi run --no-install snakemake "${LOGGER_ARGS[@]}" --configfile cfg.yaml --rerun-incomplete --cores 2 \
    >> "$CTL/stdout.log" 2>&1
SNAKEMAKE_EXIT=$?
kill "$HEARTBEAT_PID" 2>/dev/null || true
echo "$SNAKEMAKE_EXIT" > "$CTL/exitcode"
