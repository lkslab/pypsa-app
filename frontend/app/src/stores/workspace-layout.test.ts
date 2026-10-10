import { beforeEach, describe, expect, it } from "vitest"
import { useWorkspaceLayout } from "./workspace-layout"

describe("panel visibility", () => {
  const store = () => useWorkspaceLayout.getState()

  beforeEach(() => {
    useWorkspaceLayout.setState({ sidebar: true, chat: true })
  })

  it("starts with both panels on screen", () => {
    expect(useWorkspaceLayout.getInitialState().sidebar).toBe(true)
    expect(useWorkspaceLayout.getInitialState().chat).toBe(true)
  })

  it("toggle flips only the named panel", () => {
    store().toggle("sidebar")
    expect(store().sidebar).toBe(false)
    expect(store().chat).toBe(true)

    store().toggle("sidebar")
    expect(store().sidebar).toBe(true)
    expect(store().chat).toBe(true)
  })

  it("show reveals a hidden panel and leaves a visible one alone", () => {
    store().toggle("chat")
    expect(store().chat).toBe(false)

    store().show("chat")
    expect(store().chat).toBe(true)
    store().show("chat")
    expect(store().chat).toBe(true)
    expect(store().sidebar).toBe(true)
  })
})

describe("visiting projects, recents and folded categories", () => {
  const store = () => useWorkspaceLayout.getState()

  beforeEach(() => {
    useWorkspaceLayout.setState({ currentProjectId: "", recentProjects: [], foldedCategories: [] })
  })

  it("starts with nothing remembered", () => {
    const init = useWorkspaceLayout.getInitialState()
    expect(init.currentProjectId).toBe("")
    expect(init.recentProjects).toEqual([])
    expect(init.foldedCategories).toEqual([])
  })

  it("visiting on empty state sets current and leaves recent empty", () => {
    store().visitProject("p1")
    expect(store().currentProjectId).toBe("p1")
    expect(store().recentProjects).toEqual([])
  })

  it("a second visit demotes the previous current to the front of recents", () => {
    store().visitProject("p1")
    store().visitProject("p2")
    expect(store().currentProjectId).toBe("p2")
    expect(store().recentProjects).toEqual(["p1"])
  })

  it("visiting the current project is a no-op", () => {
    store().visitProject("p1")
    const before = store()
    store().visitProject("p1")
    expect(store()).toBe(before)
  })

  it("revisiting a recent makes it current without duplicating it in recents", () => {
    store().visitProject("p1")
    store().visitProject("p2")
    expect(store().recentProjects).toEqual(["p1"])
    store().visitProject("p1")
    expect(store().currentProjectId).toBe("p1")
    expect(store().recentProjects).toEqual(["p2"])
  })

  it("caps recents at 5", () => {
    for (const id of ["p1", "p2", "p3", "p4", "p5", "p6", "p7"]) store().visitProject(id)
    expect(store().currentProjectId).toBe("p7")
    expect(store().recentProjects).toEqual(["p6", "p5", "p4", "p3", "p2"])
  })

  it("toggleCategory round-trips, shared across projects", () => {
    store().toggleCategory("Runs")
    expect(store().foldedCategories).toEqual(["Runs"])
    store().toggleCategory("Reports")
    expect(store().foldedCategories).toEqual(["Runs", "Reports"])
    store().toggleCategory("Runs")
    expect(store().foldedCategories).toEqual(["Reports"])
  })

  it("visiting leaves activeSessions and sizes untouched", () => {
    useWorkspaceLayout.setState({ activeSessions: { p1: "s1" }, sizes: { shell: [20, 80] } })
    store().visitProject("p1")
    store().visitProject("p2")
    expect(store().activeSessions).toEqual({ p1: "s1" })
    expect(store().sizes).toEqual({ shell: [20, 80] })
  })
})

describe("active chat session per project", () => {
  const store = () => useWorkspaceLayout.getState()

  beforeEach(() => {
    useWorkspaceLayout.setState({ activeSessions: {} })
  })

  it("starts with nothing remembered", () => {
    expect(useWorkspaceLayout.getInitialState().activeSessions).toEqual({})
  })

  it("remembers a session per project independently", () => {
    store().setActiveSession("p1", "s1")
    store().setActiveSession("p2", "s2")
    expect(store().activeSessions).toEqual({ p1: "s1", p2: "s2" })

    store().setActiveSession("p1", "s9")
    expect(store().activeSessions).toEqual({ p1: "s9", p2: "s2" })
  })

  it("removes the entry when the session is null", () => {
    store().setActiveSession("p1", "s1")
    store().setActiveSession("p2", "s2")
    store().setActiveSession("p1", null)
    expect(store().activeSessions).toEqual({ p2: "s2" })
  })

  it("clearing an unknown project is a no-op", () => {
    store().setActiveSession("p1", "s1")
    const before = store().activeSessions
    store().setActiveSession("nope", null)
    expect(store().activeSessions).toBe(before)
  })
})

describe("panel sizes per surface", () => {
  const store = () => useWorkspaceLayout.getState()

  beforeEach(() => {
    useWorkspaceLayout.setState({ sizes: {} })
  })

  it("starts with no remembered sizes", () => {
    expect(useWorkspaceLayout.getInitialState().sizes).toEqual({})
  })

  it("keeps one layout per surface and overwrites in place", () => {
    store().setSizes("shell", [20, 80])
    store().setSizes("editor", [50, 50])
    expect(store().sizes).toEqual({ shell: [20, 80], editor: [50, 50] })

    store().setSizes("shell", [30, 70])
    expect(store().sizes).toEqual({ shell: [30, 70], editor: [50, 50] })
  })
})

describe("persistence", () => {
  const store = () => useWorkspaceLayout.getState()
  const stored = () => JSON.parse(localStorage.getItem("pypsa-workspace-layout")!)

  /** Reset to defaults, plant a payload, then take the real rehydration path. */
  const rehydrateWith = async (payload: string) => {
    useWorkspaceLayout.setState(useWorkspaceLayout.getInitialState())
    localStorage.setItem("pypsa-workspace-layout", payload)
    await useWorkspaceLayout.persist.rehydrate()
  }

  beforeEach(() => {
    useWorkspaceLayout.setState(useWorkspaceLayout.getInitialState())
    localStorage.clear()
  })

  it("writes the data fields and no actions", () => {
    store().toggle("chat")
    expect(stored().state).toEqual({
      sidebar: true,
      chat: false,
      activeSessions: {},
      sizes: {},
      recentProjects: [],
      foldedCategories: [],
      currentProjectId: "",
      pins: {},
    })
  })

  it("comes back with the booleans, sizes, sessions and current project intact", async () => {
    store().toggle("sidebar")
    store().setActiveSession("p1", "s1")
    store().setSizes("shell", [25, 75])
    store().visitProject("p1")
    store().visitProject("p2")
    const written = localStorage.getItem("pypsa-workspace-layout")!

    await rehydrateWith(written)

    expect(store().sidebar).toBe(false)
    expect(store().chat).toBe(true)
    expect(store().activeSessions).toEqual({ p1: "s1" })
    expect(store().sizes).toEqual({ shell: [25, 75] })
    expect(store().currentProjectId).toBe("p2")
    expect(store().recentProjects).toEqual(["p1"])
    expect(typeof store().visitProject).toBe("function")
  })

  it("caps a persisted payload's recents at 5", async () => {
    await rehydrateWith(
      JSON.stringify({ state: { recentProjects: ["p1", "p2", "p3", "p4", "p5", "p6"] }, version: 0 }),
    )

    expect(store().recentProjects).toEqual(["p1", "p2", "p3", "p4", "p5"])
    expect(store().foldedCategories).toEqual([])
  })

  it("drops a payload's unknown fields without crashing", async () => {
    await rehydrateWith(
      JSON.stringify({ state: { openProjects: ["p1"], currentProjectId: "p2" }, version: 0 }),
    )

    expect(store()).not.toHaveProperty("openProjects")
    expect(store().currentProjectId).toBe("p2")
    expect(store().foldedCategories).toEqual([])
  })

  it("merges a payload carrying a stray openDirs field cleanly", async () => {
    await rehydrateWith(
      JSON.stringify({
        state: { openDirs: { p1: ["results"] }, currentProjectId: "p2" },
        version: 0,
      }),
    )

    expect(store()).not.toHaveProperty("openDirs")
    expect(store().currentProjectId).toBe("p2")
    expect(store().foldedCategories).toEqual([])
  })

  it("falls back to defaults for a corrupt payload", async () => {
    await rehydrateWith(JSON.stringify({ state: "nope", version: 0 }))

    expect(store().sidebar).toBe(true)
    expect(store().chat).toBe(true)
    expect(store().activeSessions).toEqual({})
    expect(store().sizes).toEqual({})
    expect(store().currentProjectId).toBe("")
    expect(store().recentProjects).toEqual([])
    expect(store().foldedCategories).toEqual([])
  })

  it("ignores fields of the wrong type", async () => {
    await rehydrateWith(
      JSON.stringify({
        state: {
          sidebar: "yes",
          chat: 0,
          activeSessions: [1, 2],
          sizes: null,
          currentProjectId: 7,
          recentProjects: "x",
          foldedCategories: 7,
        },
        version: 0,
      }),
    )

    expect(store().sidebar).toBe(true)
    expect(store().chat).toBe(true)
    expect(store().activeSessions).toEqual({})
    expect(store().sizes).toEqual({})
    expect(store().currentProjectId).toBe("")
    expect(store().recentProjects).toEqual([])
    expect(store().foldedCategories).toEqual([])
  })

  it("keeps non-string session ids out of the restored map", async () => {
    await rehydrateWith(JSON.stringify({ state: { activeSessions: { p1: "s1", p2: 7 } }, version: 0 }))

    expect(store().activeSessions).toEqual({ p1: "s1" })
  })

  it("rebuilds malformed project arrays, dropping non-strings and dupes", async () => {
    await rehydrateWith(
      JSON.stringify({
        state: {
          recentProjects: ["p3", 7, "p3"],
          foldedCategories: ["Runs", null, "Runs"],
        },
        version: 0,
      }),
    )

    expect(store().recentProjects).toEqual(["p3"])
    expect(store().foldedCategories).toEqual(["Runs"])
  })

})

describe("stale explorerSort", () => {
  it("rehydrates a persisted payload still carrying explorerSort without it", async () => {
    useWorkspaceLayout.setState(useWorkspaceLayout.getInitialState())
    localStorage.setItem(
      "pypsa-workspace-layout",
      JSON.stringify({ state: { explorerSort: "name", foldedCategories: ["Runs"] }, version: 0 }),
    )
    await useWorkspaceLayout.persist.rehydrate()

    expect(useWorkspaceLayout.getState().foldedCategories).toEqual(["Runs"])
    expect("explorerSort" in useWorkspaceLayout.getState()).toBe(false)
  })
})

describe("pins", () => {
  const store = () => useWorkspaceLayout.getState()

  beforeEach(() => {
    useWorkspaceLayout.setState(useWorkspaceLayout.getInitialState())
    localStorage.clear()
  })

  it("toggles a pin on and off, per project and kind", () => {
    store().togglePin("A", "network", "n1")
    store().togglePin("A", "report", "r1")
    store().togglePin("B", "network", "n1")
    expect(store().pins).toEqual({ A: { network: ["n1"], report: ["r1"] }, B: { network: ["n1"] } })

    store().togglePin("A", "network", "n1")
    expect(store().pins).toEqual({ A: { report: ["r1"] }, B: { network: ["n1"] } })
    store().togglePin("A", "report", "r1")
    expect(store().pins).toEqual({ B: { network: ["n1"] } })
  })

  it("prunes ids not live and keeps the same state when nothing changes", () => {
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

  it("rehydrates a malformed pins value to {}", async () => {
    for (const bad of ["x", ["a"], 7, null]) {
      useWorkspaceLayout.setState(useWorkspaceLayout.getInitialState())
      localStorage.setItem("pypsa-workspace-layout", JSON.stringify({ state: { pins: bad }, version: 0 }))
      await useWorkspaceLayout.persist.rehydrate()
      expect(store().pins).toEqual({})
    }
  })

  it("keeps only known kinds and string ids on rehydrate, dropping empty entries", async () => {
    localStorage.setItem(
      "pypsa-workspace-layout",
      JSON.stringify({
        state: { pins: { A: { network: ["n1", 3, "n1"], bogus: ["x"], report: [] }, B: "no", C: {} } },
        version: 1,
      }),
    )
    await useWorkspaceLayout.persist.rehydrate()
    expect(store().pins).toEqual({ A: { network: ["n1"] } })
  })

  it("drops network pins stored before networks were keyed by path, keeping the other kinds", async () => {
    localStorage.setItem(
      "pypsa-workspace-layout",
      JSON.stringify({
        state: { pins: { A: { network: ["3f2a-uuid"], report: ["r1"] }, B: { network: ["x"] } } },
        version: 0,
      }),
    )
    await useWorkspaceLayout.persist.rehydrate()
    expect(store().pins).toEqual({ A: { report: ["r1"] } })
  })
})
