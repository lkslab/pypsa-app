#!/bin/bash
# Precompute the district heating areas, the subsurface temperature, the final
# energy balances and the greenhouse gas history on z3, into the app's remote
# dataset folder (scripts/precompute_input_tables.py).
#
#   RUN=/scratch/htc/$USER/<a pypsa-eur checkout at the app's pin, with a pixi env> \
#   HERE=$PWD/scripts sbatch --export=ALL,RUN=$RUN,HERE=$HERE scripts/precompute_input_tables.sbatch
#
#SBATCH --job-name=input-tables
#SBATCH --partition=small
#SBATCH --cpus-per-task=2
#SBATCH --mem=12G
#SBATCH --time=01:00:00
#SBATCH --output=input-tables-%j.log
set -eu
: "${RUN:?set RUN to a pypsa-eur checkout with a pixi env}"
OUT=${OUT:-/scratch/htc/$USER/pypsa-app/.datasets}
HERE=${HERE:-$(dirname "$0")}
"$RUN/.pixi/envs/default/bin/python" "$HERE/precompute_input_tables.py" \
  --fork-root "$RUN" --out "$OUT" --cores 2 ${ONLY:+--only $ONLY}
