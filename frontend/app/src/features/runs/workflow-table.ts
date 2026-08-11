/**
 * The workflow tab renders whatever shape Snakedispatch reports for a run's
 * rules, which is not a fixed schema — different workflows report different
 * keys, and some entries are not objects at all. The column set is derived from
 * the rows rather than declared, so it lives here where it can be checked.
 */

/** Rules scanned for column names. Enough to see the shape, cheap on a long run. */
export const RULE_SAMPLE = 50
/** Columns rendered. Past this the table stops being readable anyway. */
export const MAX_COLUMNS = 8

/** Column names for a set of rule rows, in first-seen order. */
export function ruleColumns(rules: unknown[]): string[] {
  const keys = new Set<string>()
  for (const rule of rules.slice(0, RULE_SAMPLE)) {
    if (rule && typeof rule === "object") Object.keys(rule).forEach((k) => keys.add(k))
  }
  return [...keys].slice(0, MAX_COLUMNS)
}
