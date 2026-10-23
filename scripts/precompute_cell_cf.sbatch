#!/bin/bash
# Precompute the capacity factor per weather cell for every cutout on z3,
# into the app's remote dataset folder (scripts/precompute_cell_cf.py).
#
#   RUN=/scratch/htc/$USER/pypsa-app/<a workdir with a pixi env> \
#   sbatch --export=ALL,RUN=$RUN scripts/precompute_cell_cf.sbatch
#
#SBATCH --job-name=cell-cf
#SBATCH --partition=small
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=06:00:00
#SBATCH --output=cell-cf-%j.log
set -eu
: "${RUN:?set RUN to a pypsa-eur workdir with a pixi env}"
OUT=${OUT:-/scratch/htc/$USER/pypsa-app/.datasets}
CUTOUTS=${CUTOUTS:-/scratch/htc/$USER/cutouts}
HERE=${HERE:-$(dirname "$0")}
"$RUN/.pixi/envs/default/bin/python" "$HERE/precompute_cell_cf.py" \
  --fork-root "$RUN" --out "$OUT" --cutouts "$CUTOUTS"/*.nc --nprocesses 4
