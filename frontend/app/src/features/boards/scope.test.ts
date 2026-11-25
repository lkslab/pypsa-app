import { describe, expect, it } from "vitest"
import { scopeTab } from "./scope"

describe("scopeTab", () => {
  it("points a network scope at its results section", () => {
    expect(scopeTab("network", "p", "a.nc")).toEqual({
      desc: { kind: "network", projectId: "p", path: "a.nc" },
      section: "results",
    })
  })

  it("points a run scope at its inputs section", () => {
    expect(scopeTab("run", "p", "r1")).toEqual({
      desc: { kind: "run", projectId: "p", runId: "r1" },
      section: "inputs",
    })
  })

  it("points the map scope at the project's Map tab on layers", () => {
    expect(scopeTab("map", "p", "p")).toEqual({
      desc: { kind: "map", projectId: "p" },
      section: "layers",
    })
  })
})
