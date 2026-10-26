#!/bin/bash
# Precompute the industrial sites on z3, into the app's remote dataset folder
# (scripts/precompute_industrial_sites.py).
#
#   RUN=/scratch/htc/$USER/<a pypsa-eur checkout at the app's pin, with a pixi env> \
#   sbatch --export=ALL,RUN=$RUN scripts/precompute_industrial_sites.sbatch
#
#SBATCH --job-name=industry-sites
#SBATCH --partition=small
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=01:00:00
#SBATCH --output=industry-sites-%j.log
set -eu
: "${RUN:?set RUN to a pypsa-eur checkout with a pixi env}"
OUT=${OUT:-/scratch/htc/$USER/pypsa-app/.datasets}
HERE=${HERE:-$(dirname "$0")}
"$RUN/.pixi/envs/default/bin/python" "$HERE/precompute_industrial_sites.py" \
  --fork-root "$RUN" --out "$OUT" --cores 2
