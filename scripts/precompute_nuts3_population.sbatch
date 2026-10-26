#!/bin/bash
# Precompute the population per NUTS3 region on z3, into the app's remote
# dataset folder (scripts/precompute_nuts3_population.py).
#
#   RUN=/scratch/htc/$USER/pypsa-app/<a workdir with a pixi env and the inputs> \
#   sbatch --export=ALL,RUN=$RUN scripts/precompute_nuts3_population.sbatch
#
#SBATCH --job-name=nuts3-pop
#SBATCH --partition=small
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=00:30:00
#SBATCH --output=nuts3-pop-%j.log
set -eu
: "${RUN:?set RUN to a pypsa-eur workdir with a pixi env}"
OUT=${OUT:-/scratch/htc/$USER/pypsa-app/.datasets}
HERE=${HERE:-$(dirname "$0")}
"$RUN/.pixi/envs/default/bin/python" "$HERE/precompute_nuts3_population.py" \
  --fork-root "$RUN" --out "$OUT"
