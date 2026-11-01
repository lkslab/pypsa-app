import { beforeEach, describe, expect, it } from "vitest"
import { parseSidebarState, RECENTS_CAP, useSidebarState } from "./sidebar-state"

const store = () => useSidebarState.getState()

beforeEach(() => {
  useSidebarState.setState(useSidebarState.getInitialState())
  localStorage.clear()
})

describe("sidebar visibility", () => {
  it("starts expanded and toggles", () => {
    expect(store().sidebar).toBe(true)
    store().toggleSidebar()
    expect(store().sidebar).toBe(false)
    store().setSidebar(true)
    expect(store().sidebar).toBe(true)
  })
})

describe("visitProject", () => {
  it("puts the project first and caps at the recents cap", () => {
    expect(RECENTS_CAP).toBe(5)
    for (const id of ["p1", "p2", "p3", "p4", "p5", "p6", "p7"]) store().visitProject(id)
    expect(store().recentProjects).toEqual(["p7", "p6", "p5", "p4", "p3"])
  })

  it("revisiting does not duplicate", () => {
    store().visitProject("p1")
    store().visitProject("p2")
    store().visitProject("p1")
    expect(store().recentProjects).toEqual(["p1", "p2"])
  })

  it("visiting the head is a no-op", () => {
    store().visitProject("p1")
    const before = store()
    store().visitProject("p1")
    expect(store()).toBe(before)
  })
})

describe("toggleCategory", () => {
  it("round-trips, shared across projects", () => {
    store().toggleCategory("Runs")
    store().toggleCategory("Reports")
    expect(store().foldedCategories).toEqual(["Runs", "Reports"])
    store().toggleCategory("Runs")
    expect(store().foldedCategories).toEqual(["Reports"])
  })
})

describe("pins", () => {
  it("toggles per project and kind", () => {
    store().togglePin("A", "network", "n1")
    store().togglePin("A", "report", "r1")
    store().togglePin("B", "network", "n1")
    expect(store().pins).toEqual({ A: { network: ["n1"], report: ["r1"] }, B: { network: ["n1"] } })
    store().togglePin("A", "network", "n1")
    store().togglePin("A", "report", "r1")
    expect(store().pins).toEqual({ B: { network: ["n1"] } })
  })

  it("prunes ids not live and keeps the same pins when nothing changes", () => {
    store().togglePin("A", "run", "r1")
    store().togglePin("A", "run", "r2")
    const before = store().pins
    store().prunePins("A", "run", new Set(["r1", "r2", "r3"]))
    expect(store().pins).toBe(before)
    store().prunePins("A", "run", new Set(["r2"]))
    expect(store().pins).toEqual({ A: { run: ["r2"] } })
    store().prunePins("A", "run", new Set())
    expect(store().pins).toEqual({})
  })
})

describe("persistence", () => {
  const rehydrateWith = async (payload: unknown) => {
    useSidebarState.setState(useSidebarState.getInitialState())
    localStorage.setItem("pypsa-sidebar", JSON.stringify({ state: payload, version: 0 }))
    await useSidebarState.persist.rehydrate()
  }

  it("writes the data fields under pypsa-sidebar and no actions", () => {
    store().toggleSidebar()
    expect(JSON.parse(localStorage.getItem("pypsa-sidebar")!).state).toEqual({
      sidebar: false,
      foldedCategories: [],
      pins: {},
      recentProjects: [],
    })
  })

  it("restores what it wrote", async () => {
    store().toggleSidebar()
    store().visitProject("p1")
    store().togglePin("p1", "network", "n1")
    await rehydrateWith(JSON.parse(localStorage.getItem("pypsa-sidebar")!).state)
    expect(store().sidebar).toBe(false)
    expect(store().recentProjects).toEqual(["p1"])
    expect(store().pins).toEqual({ p1: { network: ["n1"] } })
    expect(typeof store().visitProject).toBe("function")
  })

  it("drops malformed pins and recents and stray fields", async () => {
    await rehydrateWith({
      openDirs: { p1: ["x"] },
      explorerSort: "name",
      currentProjectId: "p2",
      sidebar: "yes",
      recentProjects: ["p3", 7, "p3", "p4", "p5", "p6", "p7", "p8"],
      foldedCategories: ["Runs", null, "Runs"],
      pins: { A: { network: ["n1", 3, "n1"], bogus: ["x"], report: [] }, B: "no", C: {} },
    })
    expect(store()).not.toHaveProperty("openDirs")
    expect(store()).not.toHaveProperty("explorerSort")
    expect(store()).not.toHaveProperty("currentProjectId")
    expect(store().sidebar).toBe(true)
    expect(store().recentProjects).toEqual(["p3", "p4", "p5", "p6", "p7"])
    expect(store().foldedCategories).toEqual(["Runs"])
    expect(store().pins).toEqual({ A: { network: ["n1"] } })
  })

  it("falls back to defaults for non-record input", () => {
    for (const bad of ["x", null, 7, ["a"]]) {
      expect(parseSidebarState(bad)).toEqual({ sidebar: true, foldedCategories: [], pins: {}, recentProjects: [] })
    }
    expect(parseSidebarState({ pins: ["a"] }).pins).toEqual({})
  })
})
