#!/usr/bin/env bash
# Regression gate for the @shadcn/lint configuration. Runs the configured lint
# command (the same rules `npm run lint` applies) against design-lint-fixtures/,
# a tree of components that each encode one config decision, and asserts every
# fixture matches its intent. This guards the config, not @shadcn/lint's own rule
# correctness, so a config or version change that weakens or breaks a rule fails
# here instead of shipping.
#
# Each fixture declares its expectation in an `Expect:` comment on the first line.
# A *.pass.tsx declares `Expect: clean` and must lint green. A *.fail.tsx declares
# `Expect: shadcn/<rule>` and must be flagged by that rule.
#
# Fixtures are ignored by `npm run lint` (ignorePatterns), so the gate lints them
# through .oxlintrc.fixtures.json, which extends the base config and un-ignores
# the fixture tree.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
app_dir="$repo_root/frontend/app"
cd "$app_dir"

fixtures_dir="design-lint-fixtures"
config=".oxlintrc.fixtures.json"

fail=0

# report <file> <message>
report() {
  echo "FAIL $1: $2"
  fail=1
}

while IFS= read -r file; do
  expect=$(sed -n 's/.*Expect: *//p' "$file" | head -n1)
  out=$(npx oxlint --config "$config" "$file" 2>/dev/null) && code=0 || code=$?

  case "$file" in
    *.pass.tsx)
      if [[ "$code" -ne 0 ]]; then
        report "$file" "expected clean, but oxlint reported:"$'\n'"$out"
      fi
      ;;
    *.fail.tsx)
      rule=${expect#shadcn/}
      if [[ "$code" -eq 0 ]]; then
        report "$file" "expected shadcn($rule), but oxlint found nothing"
      elif ! printf '%s' "$out" | grep -q "shadcn($rule)"; then
        report "$file" "expected shadcn($rule), got:"$'\n'"$out"
      fi
      ;;
    *)
      report "$file" "fixture name must end in .pass.tsx or .fail.tsx"
      ;;
  esac
done < <(find "$fixtures_dir" -name '*.tsx' | sort)

if [[ "$fail" -eq 0 ]]; then
  echo "design-lint-config: all fixtures match their expectation"
fi
exit $fail
