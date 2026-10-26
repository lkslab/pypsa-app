import { describe, expect, it } from "vitest"
import { scopeSection, scopeTab, SECTION_LABELS } from "./board-scope"

describe("board scopes", () => {
  it("puts a run's comparisons on the run tab's Compare section", () => {
    const scope = { kind: "compare" as const, id: "r1" }
    expect(scopeTab(scope)).toEqual({ kind: "run", runId: "r1" })
    expect(scopeSection(scope)).toBe("compare")
    expect(SECTION_LABELS[scopeSection(scope)]).toBe("Compare")
  })

  it("keeps a network's Results and a run's Inputs", () => {
    expect(scopeSection({ kind: "network", id: "n.record" })).toBe("results")
    expect(scopeSection({ kind: "run", id: "r1" })).toBe("inputs")
    expect(scopeSection({ kind: "planned", id: "s1" })).toBe("inputs")
  })
})
