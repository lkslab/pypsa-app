#!/usr/bin/env bash
# Grep-based lint for the typographic DESIGN.md opinions that @shadcn/lint has no
# rule for (uppercase, heavy weights and shadows, oversized text/radii, forbidden
# breakpoints). Colour, arbitrary values, inline styles and component restyling
# are owned by the AST-based @shadcn/lint gate inside `npm run lint`, so this
# script no longer double-covers them. Uses an ERE over the raw source instead of
# an AST, so it stays fast and catches drift a reviewer's eye would miss. Exits 1
# and prints `rule name` then `file:line:match` per hit if anything fires.
#
# SRC overrides the tree it scans (default frontend/app/src), for pointing it
# at a scratch copy in tests.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
SRC=${SRC:-"$repo_root/frontend/app/src"}
cd "$SRC"

# Test files and the two exempt component dirs never count toward a rule.
EXCLUDE='components/ui/|features/assistant/ai-elements/|\.test\.(ts|tsx):'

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

rule "uppercase" '\buppercase\b'
rule "shadow-md and up" '\bshadow-(md|lg|xl|2xl)\b'
rule "font-bold outside auth" '\bfont-bold\b' 'features/auth/'
rule "text-base/lg/xl outside reports" '\btext-(base|lg|xl)\b' 'features/reports/'
rule "text-3xl and up" '\btext-[3-9]xl\b'
rule "rounded-xl and up in feature code" '\brounded-(xl|[2-9]xl)\b'
rule "bare rounded" "[\"' ]rounded[\"' ]"
rule "sm/xl/2xl breakpoint" '\b(sm|xl|2xl):[a-z-]'
# react-hooks/exhaustive-deps is enforced repo-wide, so these ten pragmas
# across eight files are load-bearing, npm run lint fails without them,
# and are excluded here rather than deleted.
PRAGMA_FILES=(
  "components/shell/UrlSync.tsx"
  "features/charts/ChartView.tsx"
  "features/assistant/ChatPane.tsx"
  "features/reports/use-report-doc.ts"
  "features/reports/FigureChart.tsx"
  "features/reports/PlotChart.tsx"
  "lib/api/queries/runs.ts"
  "stores/use-list-state.ts"
)
PRAGMA_SITES=$(IFS='|'; echo "${PRAGMA_FILES[*]//./\\.}")
rule "eslint-disable outside the pinned files" '\beslint-disable\b' "$PRAGMA_SITES"

# The exclusion above is file-scoped, so a new eslint-disable added inside one of
# the pinned files would pass silently and a cleanup that drops a pragma there
# would go unnoticed. Pin the exact count instead: it must fail in both directions.
pragma_count=0
for f in "${PRAGMA_FILES[@]}"; do
  pragma_count=$((pragma_count + $(grep -cE '\beslint-disable\b' "$f" || true)))
done
if [[ "$pragma_count" -ne 10 ]]; then
  echo "eslint-disable pin count"
  echo "expected 10 eslint-disable pragmas across the eight pinned files, found $pragma_count"
  fail=1
fi

exit $fail
