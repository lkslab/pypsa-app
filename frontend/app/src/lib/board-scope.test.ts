import { beforeEach, describe, expect, it } from "vitest"
import { focusedGroup, openTab, useTabStore } from "@/stores/tabs"
import { isScopeOnScreen, scopeSection, scopeTab, SECTION_LABELS } from "./board-scope"

const PATH = "results/networks/base.record"

describe("board scopes", () => {
  it("puts a run's comparisons on the run tab's Results section", () => {
    const scope = { kind: "compare" as const, id: "r1" }
    expect(scopeTab(scope)).toEqual({ kind: "run", runId: "r1" })
    expect(scopeSection(scope)).toBe("results")
    expect(SECTION_LABELS[scopeSection(scope)]).toBe("Results")
  })

  it("keeps a network's Results and a run's and planned run's Inputs", () => {
    expect(scopeSection({ kind: "network", id: "n.record" })).toBe("results")
    expect(scopeSection({ kind: "run", id: "r1" })).toBe("inputs")
    expect(scopeSection({ kind: "planned", id: "s1" })).toBe("inputs")
    expect(SECTION_LABELS.inputs).toBe("Inputs")
  })
})

describe("isScopeOnScreen", () => {
  beforeEach(() => {
    useTabStore.persist?.clearStorage?.()
    useTabStore.setState(useTabStore.getInitialState())
    useTabStore.getState().setActiveProject("p1")
  })

  it("is true only with the scope's tab active on the board's section", () => {
    const scope = { kind: "network" as const, id: PATH }
    expect(isScopeOnScreen(scope)).toBe(false)
    openTab({ kind: "network", path: PATH })
    // The tab is up on its default section, the map: the board is not what the reader sees.
    expect(isScopeOnScreen(scope)).toBe(false)
    const s = useTabStore.getState()
    s.setTabState(focusedGroup(s).id, `network:${PATH}`, { section: "results" })
    expect(isScopeOnScreen(scope)).toBe(true)
    openTab({ kind: "network", path: "other.record" })
    expect(isScopeOnScreen(scope)).toBe(false)
  })

  it("tells a run tab's Inputs from its Results", () => {
    openTab({ kind: "run", runId: "r1" }, { state: { section: "results" } })
    expect(isScopeOnScreen({ kind: "compare", id: "r1" })).toBe(true)
    expect(isScopeOnScreen({ kind: "run", id: "r1" })).toBe(false)
  })

  it("takes a planned run's tab being on screen as enough, it has the one section", () => {
    openTab({ kind: "planned", sessionId: "s1" })
    expect(isScopeOnScreen({ kind: "planned", id: "s1" })).toBe(true)
  })
})
