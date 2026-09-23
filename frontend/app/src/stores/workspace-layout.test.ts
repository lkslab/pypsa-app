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

  it("clearing an unknown project with no subagent pointer either touches neither slice", () => {
    store().setActiveSession("p1", "s1")
    const beforeSubagent = store().subagentSessions
    store().setActiveSession("nope", null)
    expect(store().subagentSessions).toBe(beforeSubagent)
  })
})

describe("open child pointer per project", () => {
  const store = () => useWorkspaceLayout.getState()

  beforeEach(() => {
    useWorkspaceLayout.setState({ activeSessions: {}, subagentSessions: {} })
  })

  it("starts with nothing remembered", () => {
    expect(useWorkspaceLayout.getInitialState().subagentSessions).toEqual({})
  })

  it("open/close round-trips per project", () => {
    store().openSubagent("p1", "child1")
    expect(store().subagentSessions).toEqual({ p1: "child1" })

    store().closeSubagent("p1")
    expect(store().subagentSessions).toEqual({})
  })

  it("openSubagent overwrites the pointer, depth two replacing depth one", () => {
    store().openSubagent("p1", "child1")
    store().openSubagent("p1", "child2")
    expect(store().subagentSessions).toEqual({ p1: "child2" })
  })

  it("setActiveSession clears the project's subagent pointer", () => {
    store().openSubagent("p1", "child1")
    store().setActiveSession("p1", "s1")
    expect(store().subagentSessions).toEqual({})
  })
})

describe("runs pane state per project", () => {
  const store = () => useWorkspaceLayout.getState()

  beforeEach(() => {
    useWorkspaceLayout.setState({ runs: false, paneRuns: {} })
  })

  it("starts closed with nothing remembered", () => {
    const init = useWorkspaceLayout.getInitialState()
    expect(init.runs).toBe(false)
    expect(init.paneRuns).toEqual({})
  })

  it("toggle flips the runs panel like any other", () => {
    store().toggle("runs")
    expect(store().runs).toBe(true)
    store().toggle("runs")
    expect(store().runs).toBe(false)
  })

  it("openRunInPane adds to opened, clears from dismissed, makes it active, and shows the panel", () => {
    store().openRunInPane("p1", "r1")
    expect(store().paneRuns.p1).toEqual({ active: "r1", opened: ["r1"], dismissed: [] })
    expect(store().runs).toBe(true)
  })

  it("openRunInPane on an already-dismissed run un-dismisses it", () => {
    store().openRunInPane("p1", "r1")
    store().closePaneRun("p1", "r1")
    expect(store().paneRuns.p1.dismissed).toEqual(["r1"])

    store().openRunInPane("p1", "r1")
    expect(store().paneRuns.p1).toEqual({ active: "r1", opened: ["r1"], dismissed: [] })
  })

  it("openRunInPane does not duplicate an id already in opened", () => {
    store().openRunInPane("p1", "r1")
    store().openRunInPane("p1", "r2")
    store().openRunInPane("p1", "r1")
    expect(store().paneRuns.p1).toEqual({ active: "r1", opened: ["r1", "r2"], dismissed: [] })
  })

  it("openRunInPane keeps state independent per project", () => {
    store().openRunInPane("p1", "r1")
    store().openRunInPane("p2", "r2")
    expect(store().paneRuns).toEqual({
      p1: { active: "r1", opened: ["r1"], dismissed: [] },
      p2: { active: "r2", opened: ["r2"], dismissed: [] },
    })
  })

  it("closePaneRun dismisses a non-active run without touching active", () => {
    store().openRunInPane("p1", "r1")
    store().openRunInPane("p1", "r2")
    expect(store().paneRuns.p1.active).toBe("r2")

    store().closePaneRun("p1", "r1")
    expect(store().paneRuns.p1).toEqual({ active: "r2", opened: ["r2"], dismissed: ["r1"] })
  })

  it("closePaneRun moves active to a neighbour when the active tab closes", () => {
    store().openRunInPane("p1", "r1")
    store().openRunInPane("p1", "r2")
    store().openRunInPane("p1", "r3")
    store().setPaneActive("p1", "r2")

    store().closePaneRun("p1", "r2")
    expect(store().paneRuns.p1.active).toBe("r3")
    expect(store().paneRuns.p1.opened).toEqual(["r1", "r3"])
    expect(store().paneRuns.p1.dismissed).toEqual(["r2"])
  })

  it("closePaneRun falls back to the previous neighbour when the active tab was last", () => {
    store().openRunInPane("p1", "r1")
    store().openRunInPane("p1", "r2")

    store().closePaneRun("p1", "r2")
    expect(store().paneRuns.p1.active).toBe("r1")
  })

  it("closePaneRun on the last remaining tab clears active", () => {
    store().openRunInPane("p1", "r1")
    store().closePaneRun("p1", "r1")
    expect(store().paneRuns.p1.active).toBeNull()
  })

  it("closePaneRun on a project with no prior state creates one, dismissing the id", () => {
    // A tab the pane shows only because it is live or the newest of its
    // config (never explicitly opened) must still be dismissable.
    store().closePaneRun("p1", "r1")
    expect(store().paneRuns.p1).toEqual({ active: null, opened: [], dismissed: ["r1"] })
  })

  it("setPaneActive sets the active id without touching opened or dismissed", () => {
    store().openRunInPane("p1", "r1")
    store().closePaneRun("p1", "r1")
    store().setPaneActive("p1", "r9")
    expect(store().paneRuns.p1).toEqual({ active: "r9", opened: [], dismissed: ["r1"] })
  })

  it("setPaneActive on a project with no prior state creates one", () => {
    store().setPaneActive("p1", "r1")
    expect(store().paneRuns.p1).toEqual({ active: "r1", opened: [], dismissed: [] })
  })

  it("caps dismissed history so a long-lived project's list does not grow without bound", () => {
    for (let i = 0; i < 60; i++) {
      store().openRunInPane("p1", `r${i}`)
      store().closePaneRun("p1", `r${i}`)
    }
    expect(store().paneRuns.p1.dismissed).toHaveLength(50)
    // Oldest ids fall off first, newest kept.
    expect(store().paneRuns.p1.dismissed[0]).toBe("r10")
    expect(store().paneRuns.p1.dismissed.at(-1)).toBe("r59")
  })

  it("caps opened history the same way", () => {
    for (let i = 0; i < 60; i++) store().openRunInPane("p1", `r${i}`)
    expect(store().paneRuns.p1.opened).toHaveLength(50)
    expect(store().paneRuns.p1.opened[0]).toBe("r10")
    expect(store().paneRuns.p1.opened.at(-1)).toBe("r59")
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
      runs: false,
      activeSessions: {},
      subagentSessions: {},
      paneRuns: {},
      sizes: {},
      recentProjects: [],
      foldedCategories: [],
      currentProjectId: "",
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
          runs: "yes",
          activeSessions: [1, 2],
          paneRuns: [1, 2],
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
    expect(store().runs).toBe(false)
    expect(store().activeSessions).toEqual({})
    expect(store().paneRuns).toEqual({})
    expect(store().sizes).toEqual({})
    expect(store().currentProjectId).toBe("")
    expect(store().recentProjects).toEqual([])
    expect(store().foldedCategories).toEqual([])
  })

  it("keeps non-string session ids out of the restored map", async () => {
    await rehydrateWith(JSON.stringify({ state: { activeSessions: { p1: "s1", p2: 7 } }, version: 0 }))

    expect(store().activeSessions).toEqual({ p1: "s1" })
  })

  it("comes back with the subagent pointer intact", async () => {
    store().openSubagent("p1", "child1")
    const written = localStorage.getItem("pypsa-workspace-layout")!

    await rehydrateWith(written)

    expect(store().subagentSessions).toEqual({ p1: "child1" })
  })

  it("keeps valid subagent entries and drops junk on merge", async () => {
    await rehydrateWith(
      JSON.stringify({ state: { subagentSessions: { p1: "child1", p2: 7, p3: "" } }, version: 0 }),
    )

    expect(store().subagentSessions).toEqual({ p1: "child1" })
  })

  it("comes back with the runs panel and paneRuns intact", async () => {
    store().toggle("runs")
    store().openRunInPane("p1", "r1")
    store().openRunInPane("p1", "r2")
    store().closePaneRun("p1", "r1")
    const written = localStorage.getItem("pypsa-workspace-layout")!

    await rehydrateWith(written)

    expect(store().runs).toBe(true)
    expect(store().paneRuns).toEqual({ p1: { active: "r2", opened: ["r2"], dismissed: ["r1"] } })
  })

  it("falls back to false and an empty paneRuns for a corrupt payload", async () => {
    await rehydrateWith(JSON.stringify({ state: "nope", version: 0 }))

    expect(store().runs).toBe(false)
    expect(store().paneRuns).toEqual({})
  })

  it("drops a paneRuns entry of the wrong shape and rebuilds malformed arrays inside a valid one", async () => {
    await rehydrateWith(
      JSON.stringify({
        state: {
          paneRuns: {
            p1: { active: "r1", opened: ["r1", 7, "r1"], dismissed: [null, "r2"] },
            p2: "garbage",
            p3: 7,
          },
        },
        version: 0,
      }),
    )

    expect(store().paneRuns).toEqual({
      p1: { active: "r1", opened: ["r1"], dismissed: ["r2"] },
    })
  })

  it("ignores a non-string, non-null active field", async () => {
    await rehydrateWith(
      JSON.stringify({ state: { paneRuns: { p1: { active: 7, opened: [], dismissed: [] } } }, version: 0 } ),
    )

    expect(store().paneRuns).toEqual({ p1: { active: null, opened: [], dismissed: [] } })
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
