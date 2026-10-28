import { beforeEach, describe, expect, it } from "vitest"
import {
  focusedGroup,
  groupsOf,
  historyKey,
  isSectionVisible,
  isTabOpen,
  isTabVisible,
  mergePersistedGroups,
  projectLocation,
  resolveTab,
  tabKey,
  tabPath,
  type TabEntry,
  useTabStore,
} from "./tabs"
import { useMobileView } from "./mobile-view"

const entry = (desc: TabEntry["desc"], state: Record<string, unknown> = {}): TabEntry => ({
  key: tabKey(desc),
  desc,
  state,
})

/** tabPath -> resolveTab must land on the same tab with the same addressable state. */
const roundTrip = (e: TabEntry, projectId = "p1") => {
  const [pathname, search = ""] = tabPath(projectId, e).split("?")
  const resolved = resolveTab(pathname, search)
  expect(resolved).not.toBeNull()
  return resolved!
}

describe("tabPath / resolveTab round trip", () => {
  it("report", () => {
    const r = roundTrip(entry({ kind: "report", reportId: "r1" }))
    expect(r.projectId).toBe("p1")
    expect(r.desc).toEqual({ kind: "report", reportId: "r1" })
    expect(tabPath("p1", entry({ kind: "report", reportId: "r1" }))).toBe("/projects/p1/reports/r1")
  })

  it("run with no state", () => {
    const e = entry({ kind: "run", runId: "r1" })
    expect(tabPath("p1", e)).toBe("/projects/p1/runs/r1")
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "run", runId: "r1" })
    expect(r.addressable).toEqual({ section: null, job: null })
  })

  it("run keeps section and job, section first", () => {
    const e = entry({ kind: "run", runId: "r1" }, { job: "3", section: "jobs" })
    expect(tabPath("p1", e)).toBe("/projects/p1/runs/r1?section=jobs&job=3")
    expect(roundTrip(e).addressable).toEqual({ section: "jobs", job: "3" })
  })

  it("planned run, by its session, with no state", () => {
    const e = entry({ kind: "planned", sessionId: "s1" })
    expect(tabPath("p1", e)).toBe("/projects/p1/planned/s1")
    expect(tabKey(e.desc)).toBe("planned:s1")
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "planned", sessionId: "s1" })
    expect(r.addressable).toEqual({})
  })

  it("resolves no tab for the removed changes route", () => {
    expect(resolveTab("/projects/p1/changes")).toBeNull()
  })

  it("file keeps its nested path through the URL", () => {
    const e = entry({ kind: "file", path: "config/test/config.validator.yaml" })
    expect(tabPath("p1", e)).toBe("/projects/p1/files/config/test/config.validator.yaml")
    const r = roundTrip(e)
    expect(r.projectId).toBe("p1")
    expect(r.desc).toEqual({ kind: "file", path: "config/test/config.validator.yaml" })
    expect(r.addressable).toEqual({})
    expect(tabKey(e.desc)).toBe("file::config/test/config.validator.yaml")
  })

  it("file encodes special characters per segment", () => {
    const e = entry({ kind: "file", path: "results/a b/#1.csv" })
    expect(tabPath("p1", e)).toBe("/projects/p1/files/results/a%20b/%231.csv")
    expect(roundTrip(e).desc).toEqual({ kind: "file", path: "results/a b/#1.csv" })
  })

  it("session artifact file carries the session in the query and its key", () => {
    const e = entry({ kind: "file", path: "report.md", sessionId: "s1" })
    expect(tabPath("p1", e)).toBe("/projects/p1/files/report.md?session=s1")
    expect(roundTrip(e).desc).toEqual({ kind: "file", path: "report.md", sessionId: "s1" })
    expect(tabKey(e.desc)).toBe("file:s1:report.md")
    expect(tabKey(e.desc)).not.toBe(tabKey({ kind: "file", path: "report.md" }))
  })

  it("network with a nested record path round-trips through a splat route", () => {
    const e = entry({ kind: "network", path: "results/networks/base s_39.record" })
    expect(e.key).toBe("network:results/networks/base s_39.record")
    expect(tabPath("p1", e)).toBe("/projects/p1/networks/results/networks/base%20s_39.record")
    const r = roundTrip(e)
    expect(r.projectId).toBe("p1")
    expect(r.desc).toEqual({ kind: "network", path: "results/networks/base s_39.record" })
  })

  it("network keeps component and row", () => {
    const e = entry({ kind: "network", path: "n1" }, { component: "Generator", row: "coal 1" })
    expect(tabPath("p1", e)).toBe("/projects/p1/networks/n1?component=Generator&row=coal+1")
    const r = roundTrip(e)
    expect(r.projectId).toBe("p1")
    expect(r.desc).toEqual({ kind: "network", path: "n1" })
    expect(r.addressable).toEqual({
      component: "Generator",
      row: "coal 1",
      section: null,
      carrier: null,
      size: null,
      buscolor: null,
      width: null,
      branchcolor: null,
      buscmap: null,
      branchcmap: null,
      flow: null,
      pie: null,
      split: null,
      scale: null,
      t: null,
    })
  })

  it("network defaults to nothing selected", () => {
    const r = roundTrip(entry({ kind: "network", path: "n1" }))
    expect(r.addressable).toEqual({
      component: null,
      row: null,
      section: null,
      carrier: null,
      size: null,
      buscolor: null,
      width: null,
      branchcolor: null,
      buscmap: null,
      branchcmap: null,
      flow: null,
      pie: null,
      split: null,
      scale: null,
      t: null,
    })
    expect(tabPath("p1", entry({ kind: "network", path: "n1" }))).toBe("/projects/p1/networks/n1")
  })

  it("network keeps section and carrier", () => {
    const e = entry({ kind: "network", path: "n1" }, { section: "tables", carrier: "H2" })
    expect(tabPath("p1", e)).toBe("/projects/p1/networks/n1?section=tables&carrier=H2")
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "network", path: "n1" })
    expect(r.addressable).toEqual({
      component: null,
      row: null,
      section: "tables",
      carrier: "H2",
      size: null,
      buscolor: null,
      width: null,
      branchcolor: null,
      buscmap: null,
      branchcmap: null,
      flow: null,
      pie: null,
      split: null,
      scale: null,
      t: null,
    })
  })

  it("network omits the default map view", () => {
    expect(tabPath("p1", entry({ kind: "network", path: "n1" }, { section: "map" }))).toBe(
      "/projects/p1/networks/n1",
    )
    expect(tabPath("p1", entry({ kind: "network", path: "n1" }, { section: "map", carrier: "H2" }))).toBe(
      "/projects/p1/networks/n1?carrier=H2",
    )
  })

  it("network keeps the channel params and scale", () => {
    const channels = {
      size: "s:optimal_capacity",
      buscolor: "s:marginal_price",
      width: "a:Line.s_nom",
      branchcolor: "a:Line.carrier",
      flow: "s:p0",
    }
    const e = entry({ kind: "network", path: "n1" }, { ...channels, scale: "2" })
    const expectedParams = new URLSearchParams({ ...channels, scale: "2" })
    expect(tabPath("p1", e)).toBe(`/projects/p1/networks/n1?${expectedParams.toString()}`)
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "network", path: "n1" })
    expect(r.addressable).toEqual({
      component: null,
      row: null,
      section: null,
      carrier: null,
      ...channels,
      buscmap: null,
      branchcmap: null,
      pie: null,
      split: null,
      scale: "2",
      t: null,
    })
  })

  it("network keeps the colormap params", () => {
    const e = entry({ kind: "network", path: "n1" }, { buscmap: "magma", branchcmap: "plasma" })
    expect(tabPath("p1", e)).toBe("/projects/p1/networks/n1?buscmap=magma&branchcmap=plasma")
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "network", path: "n1" })
    expect(r.addressable.buscmap).toBe("magma")
    expect(r.addressable.branchcmap).toBe("plasma")
  })

  it("network omits the channel params, pie, split and scale at their defaults", () => {
    const e = entry(
      { kind: "network", path: "n1" },
      { size: "", buscolor: "", width: "", branchcolor: "", flow: "", pie: "1", split: "0", scale: "1" },
    )
    expect(tabPath("p1", e)).toBe("/projects/p1/networks/n1")
  })

  it("pie=0 and split=1 round trip", () => {
    const e = entry({ kind: "network", path: "n1" }, { pie: "0", split: "1" })
    expect(tabPath("p1", e)).toBe("/projects/p1/networks/n1?pie=0&split=1")
    const r = roundTrip(e)
    expect(r.addressable.pie).toBe("0")
    expect(r.addressable.split).toBe("1")
  })

  it("an old preset/buses/branches URL resolves with no residue", () => {
    const r = resolveTab("/projects/p1/networks/n1", "?preset=cost&buses=capex&branches=capex")
    expect(r).not.toBeNull()
    expect(r!.addressable).not.toHaveProperty("preset")
    expect(r!.addressable).not.toHaveProperty("buses")
    expect(r!.addressable).not.toHaveProperty("branches")
    const resolvedEntry: TabEntry = { key: tabKey(r!.desc), desc: r!.desc, state: r!.addressable }
    expect(tabPath("p1", resolvedEntry)).toBe("/projects/p1/networks/n1")
  })

  it("network keeps t and omits it when empty", () => {
    const e = entry(
      { kind: "network", path: "n1" },
      { t: "2024-01-01T00:00:00Z/2024-01-02T00:00:00Z" },
    )
    expect(tabPath("p1", e)).toBe("/projects/p1/networks/n1?t=2024-01-01T00%3A00%3A00Z%2F2024-01-02T00%3A00%3A00Z")
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "network", path: "n1" })
    expect(r.addressable.t).toBe("2024-01-01T00:00:00Z/2024-01-02T00:00:00Z")

    expect(tabPath("p1", entry({ kind: "network", path: "n1" }, { t: "" }))).toBe("/projects/p1/networks/n1")
    expect(roundTrip(entry({ kind: "network", path: "n1" })).addressable.t).toBeFalsy()
  })

  it("carries the project id through", () => {
    const r = roundTrip(entry({ kind: "network", path: "n1" }), "other-project")
    expect(r.projectId).toBe("other-project")
  })

  it("file round trip preserves a nested path", () => {
    const e = entry({ kind: "file", path: "docs/sub/deep.md" })
    expect(tabPath("p1", e)).toBe("/projects/p1/files/docs/sub/deep.md")
    const r = roundTrip(e)
    expect(r.projectId).toBe("p1")
    expect(r.desc).toEqual({ kind: "file", path: "docs/sub/deep.md" })
    expect(r.addressable).toEqual({})
    expect(tabKey({ kind: "file", path: "docs/sub/deep.md" })).toBe("file::docs/sub/deep.md")
  })

  it("file path segments are percent-encoded, not the slashes between them", () => {
    const e = entry({ kind: "file", path: "my notes/a b.md" })
    expect(tabPath("p1", e)).toBe("/projects/p1/files/my%20notes/a%20b.md")
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "file", path: "my notes/a b.md" })
  })

  it("a malformed escape in a file path resolves instead of throwing", () => {
    // A literal "%" that isn't a valid escape (e.g. a filename like "50%.md")
    // makes decodeURIComponent throw a URIError. resolveTab runs inside
    // UrlSync, above the app's only ErrorBoundary, so that throw would
    // white-screen the whole shell rather than just showing a raw path.
    const r = resolveTab("/projects/p1/files/50%.md")
    expect(r).not.toBeNull()
    expect(r!.desc).toEqual({ kind: "file", path: "50%.md" })
  })
})

describe("resolveTab", () => {
  it("returns null for the project root and non-tab routes", () => {
    expect(resolveTab("/projects/p1")).toBeNull()
    expect(resolveTab("/projects")).toBeNull()
    expect(resolveTab("/workspace")).toBeNull()
    expect(resolveTab("/workspace/networks/n1")).toBeNull()
    expect(resolveTab("/")).toBeNull()
    expect(resolveTab("/networks")).toBeNull()
    expect(resolveTab("/networks/n1")).toBeNull()
    expect(resolveTab("/runs/r1")).toBeNull()
    expect(resolveTab("/projects/p1/runs")).toBeNull()
    expect(resolveTab("/reports/r1")).toBeNull()
    expect(resolveTab("/login")).toBeNull()
  })

  it("resolves a run URL to the run tab with its section and job", () => {
    expect(resolveTab("/projects/p1/runs/r1", "?section=logs")).toEqual({
      projectId: "p1",
      desc: { kind: "run", runId: "r1" },
      addressable: { section: "logs", job: null },
    })
  })

  it("resolves an old ?view= link to section, with no view key, and re-serializes to ?section=", () => {
    const r = resolveTab("/projects/p1/networks/n1", "?view=tables")
    expect(r).not.toBeNull()
    expect(r!.desc).toEqual({ kind: "network", path: "n1" })
    expect(r!.addressable).toEqual({
      component: null,
      row: null,
      section: "tables",
      carrier: null,
      size: null,
      buscolor: null,
      width: null,
      branchcolor: null,
      buscmap: null,
      branchcmap: null,
      flow: null,
      pie: null,
      split: null,
      scale: null,
      t: null,
    })
    expect(r!.addressable).not.toHaveProperty("view")
    const resolvedEntry: TabEntry = { key: tabKey(r!.desc), desc: r!.desc, state: r!.addressable }
    expect(tabPath("p1", resolvedEntry)).toBe("/projects/p1/networks/n1?section=tables")
  })
})

describe("section and carrier history semantics", () => {
  const store = () => useTabStore.getState()

  beforeEach(() => {
    useTabStore.setState({
      projects: {
        p1: {
          groups: [{ id: "g1", entries: [entry({ kind: "network", path: "n0" })], activeKey: "network:n0" }],
          focusedGroupId: "g1",
        },
      },
      activeProjectId: "p1",
    })
  })

  it("setTabState of section on a network leaves historyKey unchanged", () => {
    const before = historyKey(store())
    store().setTabState("g1", "network:n0", { section: "map" })
    expect(historyKey(store())).toBe(before)
  })

  it("switching carrier produces a push history key", () => {
    const before = historyKey(store())
    store().setTabState("g1", "network:n0", { carrier: "H2" })
    expect(historyKey(store())).not.toBe(before)
  })

  it("switching a channel param, pie, split or scale each produces a push history key", () => {
    for (const patch of [
      { size: "s:optimal_capacity" },
      { buscolor: "s:marginal_price" },
      { width: "a:Line.s_nom" },
      { branchcolor: "a:Line.carrier" },
      { flow: "s:p0" },
      { pie: "0" },
      { split: "1" },
      { scale: "2" },
    ]) {
      const before = historyKey(store())
      store().setTabState("g1", "network:n0", patch)
      expect(historyKey(store())).not.toBe(before)
    }
  })

  it("changing a non-push slot leaves the history key unchanged", () => {
    const before = historyKey(store())
    store().setTabState("g1", "network:n0", { component: "Generator", row: "coal 1" })
    expect(historyKey(store())).toBe(before)
  })

  it("changing a run tab's section or job leaves the history key unchanged", () => {
    store().open({ kind: "run", runId: "r1" })
    const before = historyKey(store())
    store().setTabState("g1", "run:r1", { section: "config" })
    store().setTabState("g1", "run:r1", { job: "2" })
    expect(historyKey(store())).toBe(before)
  })

  it("changing t alone leaves the history key unchanged, unlike a channel param", () => {
    const before = historyKey(store())
    store().setTabState("g1", "network:n0", { t: "10/20" })
    expect(historyKey(store())).toBe(before)
    store().setTabState("g1", "network:n0", { size: "s:optimal_capacity" })
    expect(historyKey(store())).not.toBe(before)
  })
})

describe("mergePersistedGroups", () => {
  it("repairs an entry with no state rather than dropping the tab", () => {
    const { groups } = mergePersistedGroups({
      groups: [{ id: "g1", entries: [{ key: "network:abc", desc: { kind: "network", path: "abc" } }], activeKey: "network:abc" }],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries).toHaveLength(1)
    expect(groups[0].entries[0].state).toEqual({})
    // The crash this guards: tabPath reads state fields unguarded.
    expect(tabPath("p1", groups[0].entries[0])).toBe("/projects/p1/networks/abc")
  })

  it("drops entries of kinds that left the workspace", () => {
    const { groups } = mergePersistedGroups({
      groups: [
        {
          id: "g1",
          entries: [{ key: "runs", desc: { kind: "runs" }, state: {} }, entry({ kind: "network", path: "n1" })],
          activeKey: "runs",
        },
      ],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries.map((e) => e.key)).toEqual(["network:n1"])
  })

  it("knowledge is one tab per session document, its policy query in the URL", () => {
    const card = entry({ kind: "knowledge", sessionId: "s1", path: "topics/capacity-expansion" })
    expect(roundTrip(card).desc).toEqual({ kind: "knowledge", sessionId: "s1", path: "topics/capacity-expansion" })
    expect(tabPath("p1", card)).toBe("/projects/p1/knowledge/s1/topics/capacity-expansion")
    const table = entry({ kind: "knowledge", sessionId: "s1", path: "policy/DE/targets", query: "year=2030&technology=wind" })
    expect(tabPath("p1", table)).toBe("/projects/p1/knowledge/s1/policy/DE/targets?year=2030&technology=wind")
    expect(roundTrip(table).desc).toEqual(table.desc)
    expect(tabKey(table.desc)).toBe("knowledge:s1:policy/DE/targets?year=2030&technology=wind")
    expect(tabKey(card.desc)).toBe("knowledge:s1:topics/capacity-expansion")
  })

  it("context is one tab per session on /context/:sessionId", () => {
    const r = roundTrip(entry({ kind: "context", sessionId: "s1" }))
    expect(r.desc).toEqual({ kind: "context", sessionId: "s1" })
    expect(tabKey({ kind: "context", sessionId: "s1" })).toBe("context:s1")
    expect(tabPath("p1", entry({ kind: "context", sessionId: "s1" }))).toBe("/projects/p1/context/s1")
  })

  it("keeps a persisted run entry", () => {
    const { groups } = mergePersistedGroups({
      groups: [
        {
          id: "g1",
          entries: [{ key: "run:r1", desc: { kind: "run", runId: "r1" }, state: { section: "config" } }],
          activeKey: "run:r1",
        },
      ],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries.map((e) => e.key)).toEqual(["run:r1"])
    expect(groups[0].activeKey).toBe("run:r1")
    expect(tabPath("p1", groups[0].entries[0])).toBe("/projects/p1/runs/r1?section=config")
  })

  it("falls back to the empty workspace for junk", () => {
    expect(mergePersistedGroups(null).groups[0].entries).toHaveLength(0)
    expect(mergePersistedGroups({ groups: "nope" }).groups[0].entries).toHaveLength(0)
  })

  it("renames a persisted network's view to section", () => {
    const { groups } = mergePersistedGroups({
      groups: [
        {
          id: "g1",
          entries: [entry({ kind: "network", path: "n1" }, { view: "tables" })],
          activeKey: "network:n1",
        },
      ],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries[0].state).toEqual({ section: "tables" })
  })

  it("keeps an already-migrated section and just drops the stale view", () => {
    const { groups } = mergePersistedGroups({
      groups: [
        {
          id: "g1",
          entries: [entry({ kind: "network", path: "n1" }, { view: "tables", section: "map" })],
          activeKey: "network:n1",
        },
      ],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries[0].state).toEqual({ section: "map" })
  })
})

describe("rehydration", () => {
  const merge = (persisted: unknown) =>
    useTabStore.persist.getOptions().merge!(persisted, useTabStore.getInitialState()) as ReturnType<
      typeof useTabStore.getState
    >

  it("comes back with no active project, whatever was stored", () => {
    // The route names the project, so a stale one would let tabs land in a
    // workspace the user is not looking at.
    const merged = merge({ projects: { p1: { groups: [], focusedGroupId: "g1" } }, activeProjectId: "p1" })
    expect(merged.activeProjectId).toBeNull()
  })

  it("never writes the active project to storage", () => {
    const partialize = useTabStore.persist.getOptions().partialize!
    const stored = partialize({ ...useTabStore.getState(), activeProjectId: "p1" })
    expect(stored).not.toHaveProperty("activeProjectId")
  })

  it("drops network tabs persisted before they were keyed by path, keeping the rest", () => {
    const options = useTabStore.persist.getOptions()
    expect(options.version).toBe(2)
    const legacy = {
      projects: {
        p1: {
          groups: [
            {
              id: "g1",
              entries: [
                { key: "network:3f2a", desc: { kind: "network", networkId: "3f2a" }, state: {} },
                entry({ kind: "report", reportId: "r1" }),
              ],
              activeKey: "network:3f2a",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    }
    const migrated = options.migrate!(legacy, 0)
    const merged = options.merge!(migrated, useTabStore.getInitialState()) as ReturnType<
      typeof useTabStore.getState
    >
    expect(merged.projects.p1.groups[0].entries.map((e) => e.key)).toEqual(["report:r1"])
    expect(merged.projects.p1.groups[0].activeKey).toBe("report:r1")
  })

  it("drops the Context tabs a first message used to open from a v1 payload, keeping the rest", () => {
    const options = useTabStore.persist.getOptions()
    const v1 = {
      projects: {
        p1: {
          groups: [
            {
              id: "g1",
              entries: [entry({ kind: "context", sessionId: "s1" }), entry({ kind: "network", path: "n1" })],
              activeKey: "context:s1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    }
    const merged = options.merge!(options.migrate!(v1, 1), useTabStore.getInitialState()) as ReturnType<
      typeof useTabStore.getState
    >
    expect(merged.projects.p1.groups[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(merged.projects.p1.groups[0].activeKey).toBe("network:n1")
  })

  it("leaves a current-version payload untouched", () => {
    const current = { projects: {} }
    expect(useTabStore.persist.getOptions().migrate!(current, 2)).toBe(current)
  })

  it("repairs each project's slice on its own", () => {
    const merged = merge({
      projects: {
        p1: { groups: [], focusedGroupId: "g9" },
        p2: {
          groups: [{ id: "g1", entries: [entry({ kind: "network", path: "n1" })], activeKey: "gone" }],
          focusedGroupId: "g9",
        },
      },
    })
    expect(merged.projects.p1.groups).toHaveLength(1)
    expect(merged.projects.p1.groups[0].entries).toHaveLength(0)
    expect(merged.projects.p1.focusedGroupId).toBe("g1")
    expect(merged.projects.p2.groups[0].activeKey).toBe("network:n1")
    expect(merged.projects.p2.focusedGroupId).toBe("g1")
  })
})

describe("the tab store", () => {
  const store = () => useTabStore.getState()
  const group = () => focusedGroup(useTabStore.getState())
  const keys = () => group().entries.map((e) => e.key)

  beforeEach(() => {
    useTabStore.setState({
      projects: {
        p1: {
          groups: [{ id: "g1", entries: [entry({ kind: "network", path: "n0" })], activeKey: "network:n0" }],
          focusedGroupId: "g1",
        },
      },
      activeProjectId: "p1",
    })
  })

  it("leaves one empty group when the last tab closes", () => {
    store().open({ kind: "report", reportId: "r1" })
    store().close("g1", "network:n0")
    store().close("g1", "report:r1")
    expect(groupsOf(store())).toHaveLength(1)
    expect(keys()).toEqual([])
    expect(group().activeKey).toBeNull()
  })

  it("projects the empty workspace to the project root", () => {
    store().close("g1", "network:n0")
    expect(projectLocation(store())).toBe("/projects/p1")
  })

  it("appends and activates on open", () => {
    store().open({ kind: "network", path: "n1" })
    expect(keys()).toEqual(["network:n0", "network:n1"])
    expect(group().activeKey).toBe("network:n1")
  })

  it("re-activates an existing tab instead of duplicating it", () => {
    store().open({ kind: "network", path: "n1" })
    store().open({ kind: "network", path: "n0" })
    expect(keys()).toEqual(["network:n0", "network:n1"])
    expect(group().activeKey).toBe("network:n0")
  })

  describe("a background open", () => {
    it("appends behind the active tab", () => {
      store().open({ kind: "network", path: "n1" }, { background: true })
      expect(keys()).toEqual(["network:n0", "network:n1"])
      expect(group().activeKey).toBe("network:n0")
    })

    it("activates and focuses in an empty group, the tab the frame splits for", () => {
      store().close("g1", "network:n0")
      store().open({ kind: "planned", sessionId: "s1" }, { background: true })
      expect(keys()).toEqual(["planned:s1"])
      expect(group().activeKey).toBe("planned:s1")
      expect(store().projects.p1.focusedGroupId).toBe("g1")
    })

    it("leaves an already open tab where it is", () => {
      store().open({ kind: "network", path: "n1" })
      store().open({ kind: "network", path: "n0" }, { background: true })
      expect(keys()).toEqual(["network:n0", "network:n1"])
      expect(group().activeKey).toBe("network:n1")
    })

    it("seeds the new tab's state", () => {
      store().open({ kind: "network", path: "n1" }, { background: true, state: { section: "results" } })
      expect(group().entries[1].state).toEqual({ section: "results" })
    })

    it("never brings the mobile editor forward", () => {
      useMobileView.setState({ view: "chat" })
      store().open({ kind: "network", path: "n1" }, { background: true })
      expect(useMobileView.getState().view).toBe("chat")
      store().open({ kind: "network", path: "n2" })
      expect(useMobileView.getState().view).toBe("editor")
    })
  })

  it("isTabOpen sees a tab behind the active one, isTabVisible does not", () => {
    store().open({ kind: "network", path: "n1" }, { background: true })
    expect(isTabOpen("network:n1")).toBe(true)
    expect(isTabVisible("network:n1")).toBe(false)
    expect(isTabOpen("network:n2")).toBe(false)
  })

  it("isSectionVisible needs the tab on screen with that section in its state", () => {
    store().open({ kind: "run", runId: "r1" }, { state: { section: "results" } })
    expect(isSectionVisible("run:r1", "results")).toBe(true)
    expect(isSectionVisible("run:r1", "inputs")).toBe(false)
    // A tab with no stored section shows its kind's default, never a named one.
    store().open({ kind: "network", path: "n1" })
    expect(isSectionVisible("network:n1", "results")).toBe(false)
    // Behind the active tab, its stored section counts for nothing.
    expect(isSectionVisible("run:r1", "results")).toBe(false)
    expect(isSectionVisible("run:r2", "results")).toBe(false)
  })
})

describe("project scoping", () => {
  const store = () => useTabStore.getState()
  const keys = () => groupsOf(store()).flatMap((g) => g.entries.map((e) => e.key))

  beforeEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  it("keeps each project's tabs to itself", () => {
    store().setActiveProject("A")
    store().open({ kind: "network", path: "n1" })
    expect(keys()).toEqual(["network:n1"])

    store().setActiveProject("B")
    expect(keys()).toEqual([])
    store().open({ kind: "report", reportId: "r1" })
    expect(keys()).toEqual(["report:r1"])

    store().setActiveProject("A")
    expect(keys()).toEqual(["network:n1"])
  })

  it("starts a project off with one empty group", () => {
    store().setActiveProject("A")
    expect(groupsOf(store())).toHaveLength(1)
    expect(groupsOf(store())[0].entries).toEqual([])
  })

  it("no-ops with no active project", () => {
    const before = store().projects
    store().open({ kind: "network", path: "n1" })
    store().splitRight("g1", "network:n1")
    store().close("g1", "network:n1")
    store().syncFromLocation({ projectId: "A", desc: { kind: "network", path: "n1" }, addressable: {} })
    expect(store().projects).toBe(before)
    expect(keys()).toEqual([])
    expect(projectLocation(store())).toBe("/")
  })

  it("ignores a location addressing another project", () => {
    // A location for project B must never open its tab in project A, whatever
    // order the router effects happen to run in.
    store().setActiveProject("A")
    store().syncFromLocation({ projectId: "B", desc: { kind: "network", path: "n1" }, addressable: {} })
    expect(keys()).toEqual([])

    store().syncFromLocation({ projectId: "A", desc: { kind: "network", path: "n1" }, addressable: {} })
    expect(keys()).toEqual(["network:n1"])
  })

  it("clears the active project without dropping its tabs", () => {
    store().setActiveProject("A")
    store().open({ kind: "network", path: "n1" })
    store().setActiveProject(null)
    expect(keys()).toEqual([])
    store().setActiveProject("A")
    expect(keys()).toEqual(["network:n1"])
  })

  it("closes a deleted run's tab in every project", () => {
    store().setActiveProject("A")
    store().open({ kind: "run", runId: "r1" })
    store().setActiveProject("B")
    store().open({ kind: "run", runId: "r1" })
    store().open({ kind: "network", path: "n1" })
    store().closeEverywhere({ kind: "run", runId: "r1" })
    expect(keys()).toEqual(["network:n1"])
    store().setActiveProject("A")
    expect(keys()).toEqual([])
  })
})
