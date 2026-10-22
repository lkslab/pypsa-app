#!/bin/bash
# SSR-render the docs in $1 to SVG (gallery) and PNG (light + dark) in $2/$3.
set -e
S=/tmp/claude-1000/-home-lfranken--claude-spares-spare-NS7v61/b7b74dd6-40c9-4e4d-8501-7e7ea8831039/scratchpad
W=/home/lfranken/Desktop/develop-pypsa-app/pypsa-app/.claude/worktrees/resource-map-osm
IN=${1:-$S/docs5}; G=${2:-$S/gallery5}; P=${3:-$S/png5}
rm -rf $G $P; mkdir -p $P
cd $W/frontend/app && bash -lc "GALLERY_IN=$IN GALLERY_OUT=$G npm run gallery 2>&1 | grep -E 'passed|failed|Error|error' "
for f in $G/*.svg; do b=$(basename $f .svg); timeout 90 google-chrome --headless=new --no-sandbox --disable-gpu --hide-scrollbars --screenshot=$P/$b.png --window-size=920,800 file://$f >/dev/null 2>&1 || echo "png failed $b"; done
ls $P | wc -l
