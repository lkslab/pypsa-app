import { beforeEach, describe, expect, it } from "vitest"
import {
  focusedGroup,
  mergePersistedGroups,
  projectLocation,
  resolveTab,
  tabKey,
  tabPath,
  useTabStore,
  type TabEntry,
} from "./tabs"

const entry = (desc: TabEntry["desc"], state: Record<string, unknown> = {}): TabEntry => ({
  key: tabKey(desc),
  desc,
  state,
})

/** tabPath -> resolveTab must land on the same tab with the same addressable state. */
const roundTrip = (e: TabEntry) => {
  const [pathname, search = ""] = tabPath(e).split("?")
  const resolved = resolveTab(pathname, search)
  expect(resolved).not.toBeNull()
  return resolved!
}

describe("tabPath / resolveTab round trip", () => {
  it("report", () => {
    const r = roundTrip(entry({ kind: "report", reportId: "r1" }))
    expect(r.desc).toEqual({ kind: "report", reportId: "r1" })
    expect(tabPath(entry({ kind: "report", reportId: "r1" }))).toBe("/workspace/reports/r1")
  })

  it("network keeps view, component and row", () => {
    const e = entry({ kind: "network", networkId: "n1" }, { view: "tables", component: "Generator", row: "coal 1" })
    expect(tabPath(e)).toBe("/workspace/networks/n1?view=tables&component=Generator&row=coal+1")
    const r = roundTrip(e)
    expect(r.desc).toEqual({ kind: "network", networkId: "n1" })
    expect(r.addressable).toEqual({ view: "tables", component: "Generator", row: "coal 1" })
  })

  it("network defaults to the map with nothing selected", () => {
    const r = roundTrip(entry({ kind: "network", networkId: "n1" }))
    expect(r.addressable).toEqual({ view: "map", component: null, row: null })
  })

  it("network rejects an unknown view", () => {
    const r = roundTrip(entry({ kind: "network", networkId: "n1" }, { view: "wat" }))
    expect(r.addressable.view).toBe("map")
  })
})

describe("resolveTab", () => {
  it("returns null for the workspace root and non-workspace routes", () => {
    expect(resolveTab("/workspace")).toBeNull()
    expect(resolveTab("/")).toBeNull()
    expect(resolveTab("/networks")).toBeNull()
    expect(resolveTab("/networks/n1")).toBeNull()
    expect(resolveTab("/runs/r1")).toBeNull()
    expect(resolveTab("/reports/r1")).toBeNull()
    expect(resolveTab("/login")).toBeNull()
  })
})

describe("mergePersistedGroups", () => {
  it("repairs an entry with no state rather than dropping the tab", () => {
    const { groups } = mergePersistedGroups({
      groups: [{ id: "g1", entries: [{ key: "network:abc", desc: { kind: "network", networkId: "abc" } }], activeKey: "network:abc" }],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries).toHaveLength(1)
    expect(groups[0].entries[0].state).toEqual({})
    // The crash this guards: tabPath reads state.view unguarded.
    expect(tabPath(groups[0].entries[0])).toBe("/workspace/networks/abc?view=map")
  })

  it("drops entries of kinds that left the workspace", () => {
    const { groups } = mergePersistedGroups({
      groups: [
        {
          id: "g1",
          entries: [
            { key: "runs", desc: { kind: "runs" }, state: {} },
            { key: "run:r1", desc: { kind: "run", runId: "r1" }, state: {} },
            entry({ kind: "network", networkId: "n1" }),
          ],
          activeKey: "runs",
        },
      ],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries.map((e) => e.key)).toEqual(["network:n1"])
  })

  it("falls back to the empty workspace for junk", () => {
    expect(mergePersistedGroups(null).groups[0].entries).toHaveLength(0)
    expect(mergePersistedGroups({ groups: "nope" }).groups[0].entries).toHaveLength(0)
  })
})

describe("the tab store", () => {
  const store = () => useTabStore.getState()
  const group = () => focusedGroup(useTabStore.getState())
  const keys = () => group().entries.map((e) => e.key)

  beforeEach(() => {
    useTabStore.setState({
      groups: [{ id: "g1", entries: [entry({ kind: "network", networkId: "n0" })], activeKey: "network:n0" }],
      focusedGroupId: "g1",
    })
  })

  it("leaves one empty group when the last tab closes", () => {
    store().open({ kind: "report", reportId: "r1" })
    store().close("g1", "network:n0")
    store().close("g1", "report:r1")
    expect(store().groups).toHaveLength(1)
    expect(keys()).toEqual([])
    expect(group().activeKey).toBeNull()
  })

  it("projects the empty workspace to /workspace", () => {
    store().close("g1", "network:n0")
    expect(projectLocation(store())).toBe("/workspace")
  })

  it("appends and activates on open", () => {
    store().open({ kind: "network", networkId: "n1" })
    expect(keys()).toEqual(["network:n0", "network:n1"])
    expect(group().activeKey).toBe("network:n1")
  })

  it("re-activates an existing tab instead of duplicating it", () => {
    store().open({ kind: "network", networkId: "n1" })
    store().open({ kind: "network", networkId: "n0" })
    expect(keys()).toEqual(["network:n0", "network:n1"])
    expect(group().activeKey).toBe("network:n0")
  })
})
