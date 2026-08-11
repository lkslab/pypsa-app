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
  it("networks", () => {
    expect(roundTrip(entry({ kind: "networks" })).desc).toEqual({ kind: "networks" })
  })

  it("runs", () => {
    expect(roundTrip(entry({ kind: "runs" })).desc).toEqual({ kind: "runs" })
  })

  it("settings", () => {
    expect(roundTrip(entry({ kind: "settings" })).desc).toEqual({ kind: "settings" })
  })

  it("admin keeps the resource", () => {
    const r = roundTrip(entry({ kind: "admin" }, { resource: "runs" }))
    expect(r.desc).toEqual({ kind: "admin" })
    expect(r.addressable.resource).toBe("runs")
  })

  it("admin defaults to users", () => {
    expect(roundTrip(entry({ kind: "admin" })).addressable.resource).toBe("users")
  })

  it("run keeps a non-default sub tab", () => {
    const r = roundTrip(entry({ kind: "run", runId: "r1" }, { subTab: "workflow" }))
    expect(r.desc).toEqual({ kind: "run", runId: "r1" })
    expect(r.addressable.subTab).toBe("workflow")
  })

  it("run defaults to logs", () => {
    expect(roundTrip(entry({ kind: "run", runId: "r1" })).addressable.subTab).toBe("logs")
  })

  it("network keeps view, component and row", () => {
    const r = roundTrip(
      entry({ kind: "network", networkId: "n1" }, { view: "tables", component: "Generator", row: "coal 1" }),
    )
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
  it("returns null for the root and non-tab routes", () => {
    expect(resolveTab("/")).toBeNull()
    expect(resolveTab("/login")).toBeNull()
    expect(resolveTab("/nope")).toBeNull()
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
    expect(tabPath(groups[0].entries[0])).toBe("/networks/abc?view=map")
  })

  it("drops entries of a kind this build does not know", () => {
    const { groups } = mergePersistedGroups({
      groups: [{ id: "g1", entries: [entry({ kind: "networks" }), { key: "gone:1", desc: { kind: "gone" } }], activeKey: "networks" }],
      focusedGroupId: "g1",
    })
    expect(groups[0].entries.map((e) => e.key)).toEqual(["networks"])
  })

  it("falls back to the default workbench for junk", () => {
    expect(mergePersistedGroups(null).groups[0].entries.map((e) => e.key)).toEqual(["networks"])
    expect(mergePersistedGroups({ groups: "nope" }).groups[0].entries).toHaveLength(1)
  })
})

describe("the tab store", () => {
  const store = () => useTabStore.getState()
  const group = () => focusedGroup(useTabStore.getState())
  const keys = () => group().entries.map((e) => e.key)

  beforeEach(() => {
    useTabStore.setState({
      groups: [{ id: "g1", entries: [entry({ kind: "networks" })], activeKey: "networks" }],
      focusedGroupId: "g1",
    })
  })

  it("starts on the networks tab", () => {
    expect(keys()).toEqual(["networks"])
  })

  it("leaves one empty group when the last tab closes", () => {
    store().open({ kind: "settings" })
    store().close("g1", "networks")
    store().close("g1", "settings")
    expect(store().groups).toHaveLength(1)
    expect(keys()).toEqual([])
    expect(group().activeKey).toBeNull()
  })

  it("closes the sole networks tab", () => {
    store().close("g1", "networks")
    expect(keys()).toEqual([])
  })

  it("projects the empty workbench to the root", () => {
    store().close("g1", "networks")
    expect(projectLocation(store())).toBe("/")
  })

  it("reuses the one preview slot, and pins on a plain open", () => {
    store().open({ kind: "network", networkId: "n1" }, { preview: true })
    expect(keys()).toEqual(["networks", "network:n1"])

    store().open({ kind: "network", networkId: "n2" }, { preview: true })
    expect(keys()).toEqual(["networks", "network:n2"])

    store().open({ kind: "network", networkId: "n2" })
    store().open({ kind: "network", networkId: "n3" }, { preview: true })
    expect(keys()).toEqual(["networks", "network:n2", "network:n3"])
  })

  it("pins a preview tab as soon as its state changes", () => {
    store().open({ kind: "run", runId: "r1" }, { preview: true })
    expect(group().entries.at(-1)?.preview).toBe(true)
    store().setTabState("g1", "run:r1", { subTab: "outputs" })
    expect(group().entries.at(-1)?.preview).toBe(false)
  })

  it("leaves the preview flag alone when the URL drives the tab", () => {
    store().open({ kind: "run", runId: "r1" }, { preview: true })
    store().syncFromLocation({ desc: { kind: "run", runId: "r1" }, addressable: { subTab: "logs" } })
    expect(group().entries.at(-1)?.preview).toBe(true)
  })
})
