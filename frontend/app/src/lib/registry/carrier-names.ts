/**
 * How a carrier is lettered on a Result plot (`carrier-names.json`): ordered
 * phrase rules over the resolved name, so a carrier PyPSA-Eur does not ship
 * ("urban central foo pump") still reads by the convention ("District foo
 * pump"). The backend's `services/charts/display_names.py` applies the same
 * table. Ids stay raw everywhere; only the lettering changes.
 */
import table from "./carrier-names.json"

interface Rule {
  pattern: RegExp
  name: string
  dimension?: string
}

const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")

const RULES: Rule[] = table.rules.map((rule: { phrase: string; name: string; dimension?: string; whole?: boolean }) => {
  const phrase = escapeRegExp(rule.phrase)
  // whole words: no letter or digit on either side of the phrase
  const body = rule.whole ? `^${phrase}$` : `(?<![\\p{L}\\p{N}])${phrase}(?![\\p{L}\\p{N}])`
  return { pattern: new RegExp(body, "giu"), name: rule.name, dimension: rule.dimension }
})

/** The cases the table documents, `[name, dimension, shown]`; both test suites run them. */
export const CARRIER_NAME_EXAMPLES = table.examples as [string, string | null, string][]

/** pypsa's own name for a carrier a component left unnamed (`hydrogen-Carrier`). */
const CARRIER_SUFFIX = "-Carrier"

/** `name` without pypsa's `-Carrier` suffix, with every rule for `dimension` applied, then sentence-cased. */
export function displayCarrier(name: string, dimension?: string | null): string {
  let shown = name.trim()
  if (shown.endsWith(CARRIER_SUFFIX)) shown = shown.slice(0, -CARRIER_SUFFIX.length)
  for (const rule of RULES) {
    if (rule.dimension === undefined || rule.dimension === dimension) shown = shown.replace(rule.pattern, () => rule.name)
  }
  return shown.charAt(0).toUpperCase() + shown.slice(1)
}
