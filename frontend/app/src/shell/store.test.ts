import { beforeEach, describe, expect, it } from "vitest"
import { FOLDED_GROUPS_CAP, parseShellState, PINS_CAP, RECENTS_CAP, useShellStore } from "./store"

const store = () => useShellStore.getState()

beforeEach(() => {
  useShellStore.setState(useShellStore.getInitialState())
  localStorage.clear()
})

describe("sidebar visibility", () => {
  it("starts expanded and toggles", () => {
    expect(store().desktopExpanded).toBe(true)
    store().setDesktopExpanded(false)
    expect(store().desktopExpanded).toBe(false)
    store().setDesktopExpanded(true)
    expect(store().desktopExpanded).toBe(true)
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

describe("toggleFold", () => {
  it("round-trips, keyed by kind and shared across projects", () => {
    store().toggleFold("run")
    store().toggleFold("report")
    expect(store().foldedKinds).toEqual(["run", "report"])
    store().toggleFold("run")
    expect(store().foldedKinds).toEqual(["report"])
  })
})

describe("toggleGroupFold", () => {
  it("flips the default both ways when there is no entry", () => {
    store().toggleGroupFold("network:run:a", false)
    store().toggleGroupFold("network:run:b", true)
    expect(store().foldedGroups).toEqual({ "network:run:a": true, "network:run:b": false })
  })

  it("flips the stored value, ignoring the default", () => {
    store().toggleGroupFold("k", false)
    store().toggleGroupFold("k", false)
    expect(store().foldedGroups).toEqual({ k: false })
  })

  it("drops the entry toggled least recently past the cap", () => {
    expect(FOLDED_GROUPS_CAP).toBe(200)
    for (let i = 0; i < FOLDED_GROUPS_CAP; i++) store().toggleGroupFold(`g${i}`, false)
    store().toggleGroupFold("g0", false)
    store().toggleGroupFold("extra", false)
    const keys = Object.keys(store().foldedGroups)
    expect(keys).toHaveLength(FOLDED_GROUPS_CAP)
    expect(keys).not.toContain("g1")
    expect(keys.at(-1)).toBe("extra")
    expect(keys.at(-2)).toBe("g0")
  })

  it("persists across a rehydrate", async () => {
    store().toggleGroupFold("network:run:a", false)
    const saved = JSON.parse(localStorage.getItem("pypsa-sidebar")!).state
    useShellStore.setState(useShellStore.getInitialState())
    localStorage.setItem("pypsa-sidebar", JSON.stringify({ state: saved, version: 0 }))
    await useShellStore.persist.rehydrate()
    expect(store().foldedGroups).toEqual({ "network:run:a": true })
  })
})

describe("parse foldedGroups", () => {
  it("keeps boolean values only and drops a non-record", () => {
    expect(
      parseShellState({ foldedGroups: { a: true, b: "no", c: 1, d: null, e: false } }).foldedGroups,
    ).toEqual({ a: true, e: false })
    for (const bad of ["x", null, 7, ["a"]]) {
      expect(parseShellState({ foldedGroups: bad }).foldedGroups).toEqual({})
    }
  })

  it("keeps the last entries up to the cap", () => {
    const many = Object.fromEntries(
      Array.from({ length: FOLDED_GROUPS_CAP + 5 }, (_, i) => [`g${i}`, true]),
    )
    const keys = Object.keys(parseShellState({ foldedGroups: many }).foldedGroups)
    expect(keys).toHaveLength(FOLDED_GROUPS_CAP)
    expect(keys[0]).toBe("g5")
  })

  it("does not let a __proto__ key touch the prototype", () => {
    const raw = JSON.parse('{"foldedGroups":{"__proto__":true,"a":true}}')
    const groups = parseShellState(raw).foldedGroups
    expect(Object.getPrototypeOf(groups)).toBe(Object.prototype)
    expect(Object.keys(groups).sort()).toEqual(["__proto__", "a"])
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

  it("drops the oldest pin past the cap", () => {
    for (let i = 1; i <= PINS_CAP + 1; i++) store().togglePin("A", "run", `r${i}`)
    const ids = store().pins.A!.run!
    expect(ids).toHaveLength(PINS_CAP)
    expect(ids[0]).toBe("r2")
    expect(ids.at(-1)).toBe(`r${PINS_CAP + 1}`)
  })
})

describe("palette open flag", () => {
  it("defaults to closed", () => {
    expect(store().paletteOpen).toBe(false)
  })

  it("sets, and stays out of storage", () => {
    store().setPaletteOpen(true)
    expect(store().paletteOpen).toBe(true)
    store().setDesktopExpanded(false)
    expect(JSON.parse(localStorage.getItem("pypsa-sidebar")!).state).not.toHaveProperty(
      "paletteOpen",
    )
  })
})

describe("persistence", () => {
  const rehydrateWith = async (payload: unknown) => {
    useShellStore.setState(useShellStore.getInitialState())
    localStorage.setItem("pypsa-sidebar", JSON.stringify({ state: payload, version: 0 }))
    await useShellStore.persist.rehydrate()
  }

  it("writes the data fields under pypsa-sidebar and no actions", () => {
    store().setDesktopExpanded(false)
    expect(JSON.parse(localStorage.getItem("pypsa-sidebar")!).state).toEqual({
      desktopExpanded: false,
      foldedKinds: [],
      foldedGroups: {},
      pins: {},
      recentProjects: [],
    })
  })

  it("restores what it wrote", async () => {
    store().setDesktopExpanded(false)
    store().visitProject("p1")
    store().togglePin("p1", "network", "n1")
    store().toggleFold("network")
    await rehydrateWith(JSON.parse(localStorage.getItem("pypsa-sidebar")!).state)
    expect(store().desktopExpanded).toBe(false)
    expect(store().recentProjects).toEqual(["p1"])
    expect(store().pins).toEqual({ p1: { network: ["n1"] } })
    expect(store().foldedKinds).toEqual(["network"])
    expect(typeof store().visitProject).toBe("function")
  })

  it("drops malformed pins and recents and stray fields", async () => {
    await rehydrateWith({
      openDirs: { p1: ["x"] },
      explorerSort: "name",
      currentProjectId: "p2",
      desktopExpanded: "yes",
      recentProjects: ["p3", 7, "p3", "p4", "p5", "p6", "p7", "p8"],
      foldedKinds: ["run", null, "run", "bogus"],
      foldedCategories: ["Runs"],
      pins: { A: { network: ["n1", 3, "n1"], bogus: ["x"], report: [] }, B: "no", C: {} },
    })
    expect(store()).not.toHaveProperty("openDirs")
    expect(store()).not.toHaveProperty("explorerSort")
    expect(store()).not.toHaveProperty("currentProjectId")
    expect(store().desktopExpanded).toBe(true)
    expect(store().recentProjects).toEqual(["p3", "p4", "p5", "p6", "p7"])
    expect(store().foldedKinds).toEqual(["run"])
    expect(store()).not.toHaveProperty("foldedCategories")
    expect(store().pins).toEqual({ A: { network: ["n1"] } })
  })

  it("ignores the old sidebar field", () => {
    expect(parseShellState({ sidebar: false }).desktopExpanded).toBe(true)
  })

  it("falls back to defaults for non-record input", () => {
    for (const bad of ["x", null, 7, ["a"]]) {
      expect(parseShellState(bad)).toEqual({
        desktopExpanded: true,
        foldedKinds: [],
        foldedGroups: {},
        pins: {},
        recentProjects: [],
      })
    }
    expect(parseShellState({ pins: ["a"] }).pins).toEqual({})
  })
})
