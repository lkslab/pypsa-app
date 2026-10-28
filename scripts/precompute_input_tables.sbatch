#!/bin/bash
# Precompute the district heating areas, the subsurface temperature, the final
# energy balances, the greenhouse gas history and the industrial heat demand by
# temperature band on z3, into the app's remote dataset folder
# (scripts/precompute_input_tables.py). 24G: the fork's industrial production
# rule declares 2 GB and takes about 16.
#
#   RUN=/scratch/htc/$USER/<a pypsa-eur checkout at the app's pin, with a pixi env> \
#   HERE=$PWD/scripts sbatch --export=ALL,RUN=$RUN,HERE=$HERE scripts/precompute_input_tables.sbatch
#
#SBATCH --job-name=input-tables
#SBATCH --partition=small
#SBATCH --cpus-per-task=2
#SBATCH --mem=24G
#SBATCH --time=02:00:00
#SBATCH --output=input-tables-%j.log
set -eu
: "${RUN:?set RUN to a pypsa-eur checkout with a pixi env}"
OUT=${OUT:-/scratch/htc/$USER/pypsa-app/.datasets}
HERE=${HERE:-$(dirname "$0")}
"$RUN/.pixi/envs/default/bin/python" "$HERE/precompute_input_tables.py" \
  --fork-root "$RUN" --out "$OUT" --cores 2 ${ONLY:+--only $ONLY}
