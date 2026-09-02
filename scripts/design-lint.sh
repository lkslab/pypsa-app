#!/usr/bin/env bash
# Grep-based lint for the class-name rules in DESIGN.md (palette, spacing,
# typography). Uses an ERE over the raw source instead of an AST, so it stays
# fast and catches drift a reviewer's eye would miss. Exits 1 and prints
# `rule name` then `file:line:match` per hit if anything fires.
#
# SRC overrides the tree it scans (default frontend/app/src), for pointing it
# at a scratch copy in tests.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
SRC=${SRC:-"$repo_root/frontend/app/src"}
cd "$SRC"

# Test files and the three exempt component dirs never count toward a rule.
EXCLUDE='components/ui/|components/niko-table/|components/ai-elements/|\.test\.(ts|tsx):'

fail=0

# rule <name> <ERE> [extra-exclude-ERE]
rule() {
  local name=$1 pattern=$2 extra=${3:-}
  local hits
  hits=$(grep -rnoE --include='*.tsx' --include='*.ts' -e "$pattern" . | grep -vE "$EXCLUDE" || true)
  if [[ -n "$extra" ]]; then
    hits=$(printf '%s' "$hits" | grep -vE "$extra" || true)
  fi
  if [[ -n "$hits" ]]; then
    echo "$name"
    printf '%s\n' "$hits"
    fail=1
  fi
}

rule "raw palette class" '\b([a-z-]+:)*(text|bg|border|ring|fill|stroke|outline|decoration|from|to|via)-(slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|white|black)(-[0-9]+)?(/[0-9]+)?\b'
rule "hex or oklch in className" 'className=[^>]*(#[0-9a-fA-F]{3,8}\b|oklch\()'
rule "arbitrary px/rem size" '-\[[0-9.]+(px|rem)\]'
rule "uppercase" '\buppercase\b'
rule "shadow-md and up" '\bshadow-(md|lg|xl|2xl)\b'
rule "font-bold outside auth" '\bfont-bold\b' 'features/auth/'
rule "text-base/lg/xl outside reports" '\btext-(base|lg|xl)\b' 'features/reports/'
rule "text-3xl and up" '\btext-[3-9]xl\b'
rule "rounded-xl and up in feature code" '\brounded-(xl|[2-9]xl)\b'
rule "bare rounded" "[\"' ]rounded[\"' ]"
# phase 5: rule "sm/xl/2xl breakpoint" '\b(sm|xl|2xl):[a-z-]'

exit $fail
