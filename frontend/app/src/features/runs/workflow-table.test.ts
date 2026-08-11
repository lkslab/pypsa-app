import { describe, expect, it } from "vitest"
import { MAX_COLUMNS, RULE_SAMPLE, ruleColumns } from "./workflow-table"

describe("ruleColumns", () => {
  it("has no columns for no rules", () => {
    expect(ruleColumns([])).toEqual([])
  })

  it("unions the keys across heterogeneous rows, in first-seen order", () => {
    const columns = ruleColumns([
      { name: "solve", jobs: 2 },
      { name: "plot", output: "x.png" },
    ])
    expect(columns).toEqual(["name", "jobs", "output"])
  })

  it("skips rows that are not objects", () => {
    expect(ruleColumns(["all", null, { name: "solve" }, 7])).toEqual(["name"])
  })

  it("has no columns when no row is an object", () => {
    expect(ruleColumns(["all", "solve"])).toEqual([])
  })

  it("stops looking after the sample, so a late key is not scanned for", () => {
    const rules = [
      ...Array.from({ length: RULE_SAMPLE }, () => ({ name: "x" })),
      { surprise: 1 },
    ]
    expect(ruleColumns(rules)).toEqual(["name"])
  })

  it("caps the columns a wide rule can produce", () => {
    const wide = Object.fromEntries(
      Array.from({ length: MAX_COLUMNS + 5 }, (_, i) => [`k${i}`, i]),
    )
    expect(ruleColumns([wide])).toHaveLength(MAX_COLUMNS)
  })
})
