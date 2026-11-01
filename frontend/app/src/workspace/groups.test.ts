/**
 * The split-group operations and the persist merge, the two parts of this store
 * that carry real branching. The merge is defensive code guarding a crash its
 * own comment names, so it is checked against the shapes it claims to survive.
 */
import { beforeEach, describe, expect, it } from "vitest"
import { tabKey } from "./codec"
import { groupsOf, useTabStore } from "./store"
import type { TabEntry } from "./types"

const store = () => useTabStore.getState()
const groups = () => groupsOf(store())
const group = (i: number) => groups()[i]!
const keysOf = (i: number) => group(i).entries.map((e) => e.key)

const NET1 = tabKey({ kind: "network", path: "n1" })
const NET2 = tabKey({ kind: "network", path: "n2" })
const REP1 = tabKey({ kind: "report", reportId: "r1" })

beforeEach(() => {
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  store().setActiveProject("p1")
})

describe("splitRight", () => {
  it("mints a second group and leaves the tab in the first", () => {
    store().open({ kind: "network", path: "n1" })
    store().splitRight(group(0).id, NET1)

    expect(groups()).toHaveLength(2)
    expect(keysOf(0)).toContain(NET1)
    expect(keysOf(1)).toEqual([NET1])
    expect(store().projects.p1!.focusedGroupId).toBe(group(1).id)
  })

  it("gives the copy its own state, so the two panes diverge", () => {
    store().open({ kind: "network", path: "n1" })
    const g0 = group(0).id
    store().setFields(g0, NET1, { component: "Bus" })
    store().splitRight(g0, NET1)

    store().setFields(group(1).id, NET1, { component: "Generator" })

    const stateIn = (i: number) => group(i).entries.find((e) => e.key === NET1)!.state
    expect(stateIn(0).fields.component).toBe("Bus")
    expect(stateIn(1).fields.component).toBe("Generator")
  })

  it("activates the existing copy rather than adding a second one", () => {
    store().open({ kind: "network", path: "n1" })
    store().splitRight(group(0).id, NET1)
    store().splitRight(group(0).id, NET1)

    expect(groups()).toHaveLength(2)
    expect(keysOf(1)).toEqual([NET1])
    expect(group(1).activeKey).toBe(NET1)
  })

  it("ignores a tab that is not there", () => {
    const before = JSON.stringify(groups())
    store().splitRight(group(0).id, NET2)
    expect(JSON.stringify(groups())).toBe(before)
  })
})

describe("moveToOtherGroup", () => {
  it("moves rather than copies", () => {
    store().open({ kind: "report", reportId: "r1" })
    store().open({ kind: "network", path: "n1" })
    store().moveToOtherGroup(group(0).id, NET1)

    expect(groups()).toHaveLength(2)
    expect(keysOf(0)).not.toContain(NET1)
    expect(keysOf(1)).toEqual([NET1])
  })

  it("collapses a group it would otherwise empty, keeping the moved tab", () => {
    store().open({ kind: "report", reportId: "r1" })
    store().moveToOtherGroup(group(0).id, REP1)
    expect(groups()).toHaveLength(1)
    expect(keysOf(0)).toEqual([REP1])
  })

  it("drops the duplicate when the destination already holds the artifact", () => {
    store().open({ kind: "report", reportId: "r1" })
    store().open({ kind: "network", path: "n1" })
    store().splitRight(group(0).id, NET1)
    store().focusGroup(group(0).id)
    store().moveToOtherGroup(group(0).id, NET1)

    expect(keysOf(1)).toEqual([NET1])
    expect(keysOf(0)).not.toContain(NET1)
  })
})

describe("closeEverywhere", () => {
  it("removes the artifact from both groups at once", () => {
    store().open({ kind: "network", path: "n1" })
    store().splitRight(group(0).id, NET1)
    store().closeEverywhere({ kind: "network", path: "n1" })

    expect(groups().flatMap((g) => g.entries.map((e) => e.key))).not.toContain(NET1)
  })

  it("leaves one empty group when it closes everything", () => {
    store().open({ kind: "network", path: "n1" })
    store().closeEverywhere({ kind: "network", path: "n1" })
    expect(groups()).toHaveLength(1)
    expect(group(0).entries).toHaveLength(0)
    expect(group(0).activeKey).toBeNull()
  })

  it("sweeps every project, with no project active", () => {
    // Deletes are fired from the list pages, which are outside any workspace.
    store().open({ kind: "network", path: "n1" })
    store().setActiveProject("p2")
    store().open({ kind: "network", path: "n1" })
    store().open({ kind: "report", reportId: "r1" })
    store().setActiveProject(null)

    store().closeEverywhere({ kind: "network", path: "n1" })

    const keysIn = (id: string) => store().projects[id]!.groups.flatMap((g) => g.entries.map((e) => e.key))
    expect(keysIn("p1")).toEqual([])
    expect(keysIn("p2")).toEqual([REP1])
  })
})

describe("closeTabInProject", () => {
  it("closes one project's tab from outside that project", () => {
    store().open({ kind: "network", path: "n1" })
    store().open({ kind: "report", reportId: "r1" })
    store().setActiveProject(null)

    store().closeTabInProject("p1", NET1)

    expect(store().projects.p1!.groups.flatMap((g) => g.entries.map((e) => e.key))).toEqual([REP1])
  })

  it("leaves the other projects alone", () => {
    store().open({ kind: "network", path: "n1" })
    store().setActiveProject("p2")
    store().open({ kind: "network", path: "n1" })

    store().closeTabInProject("p1", NET1)

    expect(store().projects.p2!.groups[0]!.entries.map((e) => e.key)).toEqual([NET1])
  })
})

describe("removeProject", () => {
  it("drops the deleted project's slice", () => {
    store().open({ kind: "network", path: "n1" })
    store().setActiveProject(null)

    store().removeProject("p1")

    expect(store().projects.p1).toBeUndefined()
  })
})

describe("persist merge", () => {
  /** Feed a persisted project slice through the store's own merge, as rehydration would. */
  const merge = (persisted: unknown) => {
    const options = useTabStore.persist.getOptions()
    const merged = options.merge!({ projects: { p1: persisted } }, useTabStore.getInitialState()) as ReturnType<
      typeof store
    >
    return merged.projects.p1!
  }

  it("restores a well-formed blob unchanged", () => {
    const entries: TabEntry[] = [{ key: NET1, desc: { kind: "network", path: "n1" }, state: { fields: {}, scratch: {} } }]
    const merged = merge({ groups: [{ id: "g1", entries, activeKey: NET1 }], focusedGroupId: "g1" })
    expect(merged.groups).toHaveLength(1)
    expect(merged.groups[0]!.entries.map((e) => e.key)).toEqual([NET1])
  })

  it("falls back to the empty workspace for junk", () => {
    for (const junk of [null, undefined, {}, { groups: "nope" }, { groups: [] }]) {
      const merged = merge(junk)
      expect(merged.groups).toHaveLength(1)
      expect(merged.groups[0]!.entries).toHaveLength(0)
    }
  })

  it("keeps a persisted sole empty group as the empty workspace", () => {
    const merged = merge({ groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" })
    expect(merged.groups).toHaveLength(1)
    expect(merged.groups[0]!.entries).toHaveLength(0)
    expect(merged.groups[0]!.activeKey).toBeNull()
  })

  it("drops entries this build cannot render, rather than crashing on them later", () => {
    const merged = merge({
      groups: [
        {
          id: "g1",
          entries: [
            { key: NET1, desc: { kind: "network", path: "n1" }, state: { fields: {}, scratch: {} } },
            { key: "x", desc: { kind: "hologram" }, state: { fields: {}, scratch: {} } },
            null,
            "not-an-entry",
          ],
          activeKey: NET1,
        },
      ],
      focusedGroupId: "g1",
    })
    expect(merged.groups[0]!.entries.map((e) => e.key)).toEqual([NET1])
  })

  it("dedupes group ids and keeps at most two groups", () => {
    const entries = [{ key: NET1, desc: { kind: "network", path: "n1" }, state: { fields: {}, scratch: {} } }]
    const merged = merge({
      groups: [
        { id: "g1", entries, activeKey: NET1 },
        { id: "g1", entries, activeKey: NET1 },
        { id: "g2", entries, activeKey: NET1 },
        { id: "g3", entries, activeKey: NET1 },
      ],
      focusedGroupId: "g1",
    })
    expect(merged.groups.map((g) => g.id)).toEqual(["g1", "g2"])
  })

  it("dedupes tabs within a group", () => {
    const dup = { key: NET1, desc: { kind: "network", path: "n1" }, state: { fields: {}, scratch: {} } }
    const merged = merge({ groups: [{ id: "g1", entries: [dup, dup], activeKey: NET1 }], focusedGroupId: "g1" })
    expect(merged.groups[0]!.entries).toHaveLength(1)
  })

  it("repairs an activeKey pointing at a tab that is gone", () => {
    const entries = [{ key: NET1, desc: { kind: "network", path: "n1" }, state: { fields: {}, scratch: {} } }]
    const merged = merge({ groups: [{ id: "g1", entries, activeKey: "vanished" }], focusedGroupId: "g1" })
    expect(merged.groups[0]!.activeKey).toBe(NET1)
  })

  it("repairs a focusedGroupId naming no surviving group", () => {
    const entries = [{ key: NET1, desc: { kind: "network", path: "n1" }, state: { fields: {}, scratch: {} } }]
    const merged = merge({ groups: [{ id: "g1", entries, activeKey: NET1 }], focusedGroupId: "g9" })
    expect(merged.focusedGroupId).toBe("g1")
  })

  it("drops a group left with no renderable entries", () => {
    const merged = merge({
      groups: [
        { id: "g1", entries: [{ key: NET1, desc: { kind: "network", path: "n1" }, state: { fields: {}, scratch: {} } }], activeKey: NET1 },
        { id: "g2", entries: [{ desc: { kind: "nonsense" } }], activeKey: null },
      ],
      focusedGroupId: "g2",
    })
    expect(merged.groups.map((g) => g.id)).toEqual(["g1"])
    expect(merged.focusedGroupId).toBe("g1")
  })
})
