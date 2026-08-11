import { describe, expect, it } from "vitest"
import { networkSummary } from "./ReportsTool"

const names = new Map([
  ["a", "Alpha"],
  ["b", "Beta"],
  ["c", "Gamma"],
  ["d", "Delta"],
])

describe("networkSummary", () => {
  it("no networks, no subtitle", () => {
    expect(networkSummary([], names)).toEqual({ subtitle: undefined, title: undefined })
  })

  it("lists one or two names in full", () => {
    expect(networkSummary(["a"], names).subtitle).toBe("Alpha")
    expect(networkSummary(["a", "b"], names).subtitle).toBe("Alpha, Beta")
  })

  it("counts the rest past two", () => {
    expect(networkSummary(["a", "b", "c", "d"], names)).toEqual({
      subtitle: "Alpha, Beta +2",
      title: "Alpha, Beta, Gamma, Delta",
    })
  })

  it("skips ids the lookup does not cover", () => {
    expect(networkSummary(["a", "gone", "b"], names).subtitle).toBe("Alpha, Beta")
    expect(networkSummary(["gone"], names).subtitle).toBeUndefined()
  })
})
