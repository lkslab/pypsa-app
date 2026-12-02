import { beforeEach, describe, expect, it } from "vitest"
import { pushFields } from "./codec"
import { allFields, KINDS, type TabDescriptor, type TabKindId } from "./kinds"
import { tabKey } from "./codec"
import { focusedGroup, groupsOf, historyKey, projectLocation, useTabStore } from "./store"
import { parseProjectTabs } from "./persistence"
import { nonDefault } from "./field-probe"
import type { TabEntry, TabKind } from "./types"

const entry = (desc: TabEntry["desc"], fields: TabEntry["state"]["fields"] = {}): TabEntry => ({
  key: tabKey(desc),
  desc,
  state: { fields, scratch: {} },
})

describe("history semantics", () => {
  const store = () => useTabStore.getState()
  const DESCS: Record<TabKindId, TabDescriptor> = {
    map: { kind: "map", projectId: "p1" },
    network: { kind: "network", path: "n0", projectId: "p1" },
    report: { kind: "report", reportId: "r0", projectId: "p1" },
    run: { kind: "run", runId: "r0", projectId: "p1" },
  }
  const kinds = Object.entries(KINDS) as [TabKindId, TabKind][]

  describe.each(kinds)("kind %s", (id, kind) => {
    const desc = DESCS[id]
    const key = tabKey(desc)

    beforeEach(() => {
      useTabStore.setState({
        projects: {
          p1: {
            groups: [{ id: "g1", entries: [entry(desc)], activeKey: key }],
            focusedGroupId: "g1",
          },
        },
        activeProjectId: "p1",
      })
    })

    it("every push field moves the history key", () => {
      for (const name of pushFields(kind)) {
        const before = historyKey(store())
        store().setFields("g1", key, {
          [name]: nonDefault(allFields(kind).find((f) => f.name === name)!),
        })
        expect(historyKey(store()), name).not.toBe(before)
      }
    })

    it("every replace field leaves the history key", () => {
      const replace = allFields(kind).filter((f) => f.history === "replace")
      for (const f of replace) {
        const before = historyKey(store())
        store().setFields("g1", key, { [f.name]: nonDefault(f) })
        expect(historyKey(store()), f.name).toBe(before)
      }
    })
  })

  it("a push field after a replace field still moves the key", () => {
    const desc = DESCS.network
    useTabStore.setState({
      projects: {
        p1: {
          groups: [{ id: "g1", entries: [entry(desc)], activeKey: tabKey(desc) }],
          focusedGroupId: "g1",
        },
      },
      activeProjectId: "p1",
    })
    const before = historyKey(store())
    store().setFields("g1", "network:n0", { t: "10/20" })
    expect(historyKey(store())).toBe(before)
    store().setFields("g1", "network:n0", { size: "s:optimal_capacity" })
    expect(historyKey(store())).not.toBe(before)
  })
})

describe("parseProjectTabs", () => {
  it("keeps an entry whose state is missing or partial, rebuilt empty, and drops its stray state", () => {
    const { groups } = parseProjectTabs(
      {
        groups: [
          {
            id: "g1",
            entries: [
              { key: "stale", desc: { kind: "network", path: "a", projectId: "p1" } },
              {
                key: "network:b",
                desc: { kind: "network", path: "b", projectId: "p1" },
                state: { section: "tables" },
              },
              {
                key: "network:c",
                desc: { kind: "network", path: "c", projectId: "p1" },
                state: { fields: { section: "tables", bogus: "x" } },
              },
            ],
            activeKey: "network:a",
          },
        ],
        focusedGroupId: "g1",
      },
      "p1",
    )
    expect(groups[0].entries.map((e) => [e.key, e.state])).toEqual([
      ["network:a", { fields: {}, scratch: {} }],
      ["network:b", { fields: {}, scratch: {} }],
      ["network:c", { fields: { section: "tables" }, scratch: {} }],
    ])
    useTabStore.setState({
      projects: { p1: { groups, focusedGroupId: "g1" } },
      activeProjectId: "p1",
    })
    expect(projectLocation(useTabStore.getState())).toBe("/projects/p1/networks/a")
  })

  it("drops a persisted field value its codec rejects", () => {
    const { groups } = parseProjectTabs(
      {
        groups: [
          {
            id: "g1",
            entries: [
              {
                key: "network:a",
                desc: { kind: "network", path: "a", projectId: "p1" },
                state: { fields: { pie: "maybe", section: "tables" }, scratch: {} },
              },
            ],
            activeKey: "network:a",
          },
        ],
        focusedGroupId: "g1",
      },
      "p1",
    )
    expect(groups[0].entries[0].state.fields).toEqual({ section: "tables" })
  })

  it("drops entries of kinds that left the workspace", () => {
    const { groups } = parseProjectTabs(
      {
        groups: [
          {
            id: "g1",
            entries: [
              { key: "runs", desc: { kind: "runs" }, state: { fields: {}, scratch: {} } },
              entry({ kind: "network", path: "n1", projectId: "p1" }),
            ],
            activeKey: "runs",
          },
        ],
        focusedGroupId: "g1",
      },
      "p1",
    )
    expect(groups[0].entries.map((e) => e.key)).toEqual(["network:n1"])
  })

  it("keeps a persisted run entry", () => {
    const { groups } = parseProjectTabs(
      {
        groups: [
          {
            id: "g1",
            entries: [
              {
                key: "run:r1",
                desc: { kind: "run", runId: "r1", projectId: "p1" },
                state: { fields: { section: "config" }, scratch: {} },
              },
            ],
            activeKey: "run:r1",
          },
        ],
        focusedGroupId: "g1",
      },
      "p1",
    )
    expect(groups[0].entries.map((e) => e.key)).toEqual(["run:r1"])
    expect(groups[0].activeKey).toBe("run:r1")
    expect(groups[0].entries[0].state).toEqual({ fields: { section: "config" }, scratch: {} })
  })

  it("falls back to the empty workspace for junk", () => {
    expect(parseProjectTabs(null, "p1").groups[0].entries).toHaveLength(0)
    expect(parseProjectTabs({ groups: "nope" }, "p1").groups[0].entries).toHaveLength(0)
  })
})

describe("rehydration", () => {
  const rehydrateWith = async (payload: unknown) => {
    useTabStore.setState(useTabStore.getInitialState())
    localStorage.setItem("pypsa-workspace", JSON.stringify(payload))
    await useTabStore.persist.rehydrate()
    return useTabStore.getState()
  }

  beforeEach(() => localStorage.clear())

  it("comes back with no active project, whatever was stored", async () => {
    // The route names the project, so a stale one would let tabs land in a
    // workspace the user is not looking at.
    const merged = await rehydrateWith({
      state: { projects: { p1: { groups: [], focusedGroupId: "g1" } }, activeProjectId: "p1" },
      version: 0,
    })
    expect(merged.activeProjectId).toBeNull()
  })

  it("never writes the active project to storage", () => {
    const partialize = useTabStore.persist.getOptions().partialize!
    const stored = partialize({ ...useTabStore.getState(), activeProjectId: "p1" })
    expect(stored).not.toHaveProperty("activeProjectId")
  })

  it("persists under pypsa-workspace with no migration", () => {
    const options = useTabStore.persist.getOptions()
    expect(options.name).toBe("pypsa-workspace")
    expect(options.migrate).toBeUndefined()
  })

  it("drops a stored entry whose descriptor is no longer valid, keeping the rest", async () => {
    const merged = await rehydrateWith({
      state: {
        projects: {
          p1: {
            groups: [
              {
                id: "g1",
                entries: [
                  {
                    key: "network:3f2a",
                    desc: { kind: "network", networkId: "3f2a", projectId: "p1" },
                    state: { fields: {}, scratch: {} },
                  },
                  entry({ kind: "report", reportId: "r1", projectId: "p1" }),
                ],
                activeKey: "network:3f2a",
              },
            ],
            focusedGroupId: "g1",
          },
        },
      },
      version: 0,
    })
    expect(merged.projects.p1.groups[0].entries.map((e) => e.key)).toEqual(["report:r1"])
    expect(merged.projects.p1.groups[0].activeKey).toBe("report:r1")
  })

  it("repairs each project's slice on its own", async () => {
    const merged = await rehydrateWith({
      version: 0,
      state: {
        projects: {
          p1: { groups: [], focusedGroupId: "g9" },
          p2: {
            groups: [
              {
                id: "g1",
                entries: [entry({ kind: "network", path: "n1", projectId: "p2" })],
                activeKey: "gone",
              },
            ],
            focusedGroupId: "g9",
          },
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
          groups: [
            {
              id: "g1",
              entries: [entry({ kind: "network", path: "n0", projectId: "p1" })],
              activeKey: "network:n0",
            },
          ],
          focusedGroupId: "g1",
        },
      },
      activeProjectId: "p1",
    })
  })

  it("leaves one empty group when the last tab closes", () => {
    store().open({ kind: "report", reportId: "r1", projectId: "p1" })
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

  it("projects a network's fields in declaration order, skipping empties and defaults", () => {
    useTabStore.setState({
      projects: {
        p1: {
          groups: [
            {
              id: "g1",
              entries: [
                entry(
                  { kind: "network", path: "n0", projectId: "p1" },
                  { section: "tables", carrier: "H2", pie: "0", flow: "1" },
                ),
              ],
              activeKey: "network:n0",
            },
          ],
          focusedGroupId: "g1",
        },
      },
      activeProjectId: "p1",
    })
    expect(projectLocation(store())).toBe(
      "/projects/p1/networks/n0?section=tables&carrier=H2&pie=0",
    )
  })

  it("stores no defaults: a default or empty write removes the key", () => {
    store().setFields("g1", "network:n0", { section: "tables", pie: "0" })
    expect(group().entries[0].state.fields).toEqual({ section: "tables", pie: "0" })
    store().setFields("g1", "network:n0", { section: "results", pie: "" })
    expect(group().entries[0].state.fields).toEqual({})
  })

  it("keeps scratch apart from fields", () => {
    store().setScratch("g1", "network:n0", "map", { branch: "Line:L1" })
    expect(group().entries[0].state).toEqual({
      fields: {},
      scratch: { map: { branch: "Line:L1" } },
    })
  })

  it("clears a stored field when the URL no longer carries it", () => {
    const desc: TabDescriptor = { kind: "network", path: "n0", projectId: "p1" }
    store().setFields("g1", "network:n0", { carrier: "H2", size: "none" })
    store().syncFromLocation({ desc, fields: { carrier: null, size: "none" } })
    expect(group().entries[0].state.fields).toEqual({ size: "none" })
  })

  it("treats a URL default as already in sync", () => {
    const desc: TabDescriptor = { kind: "network", path: "n0", projectId: "p1" }
    const before = store().projects
    store().syncFromLocation({ desc, fields: { section: "results", pie: "1", carrier: "" } })
    expect(store().projects).toBe(before)
  })

  it("gives a split copy its own fields and scratch, so the panes diverge", () => {
    store().setFields("g1", "network:n0", { carrier: "H2" })
    store().setScratch("g1", "network:n0", "map", { selection: ["a"] })
    store().splitRight("g1", "network:n0")
    const [left, right] = groupsOf(store())
    expect(right.entries[0].state).toEqual(left.entries[0].state)
    store().setFields(right.id, "network:n0", { carrier: "AC" })
    store().setScratch(right.id, "network:n0", "map", { selection: ["b"] })
    const [l, r] = groupsOf(store())
    expect(l.entries[0].state).toEqual({
      fields: { carrier: "H2" },
      scratch: { map: { selection: ["a"] } },
    })
    expect(r.entries[0].state).toEqual({
      fields: { carrier: "AC" },
      scratch: { map: { selection: ["b"] } },
    })
  })

  it("appends and activates on open", () => {
    store().open({ kind: "network", path: "n1", projectId: "p1" })
    expect(keys()).toEqual(["network:n0", "network:n1"])
    expect(group().activeKey).toBe("network:n1")
  })

  it("re-activates an existing tab instead of duplicating it", () => {
    store().open({ kind: "network", path: "n1", projectId: "p1" })
    store().open({ kind: "network", path: "n0", projectId: "p1" })
    expect(keys()).toEqual(["network:n0", "network:n1"])
    expect(group().activeKey).toBe("network:n0")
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
    store().open({ kind: "network", path: "n1", projectId: "A" })
    expect(keys()).toEqual(["network:n1"])

    store().setActiveProject("B")
    expect(keys()).toEqual([])
    store().open({ kind: "report", reportId: "r1", projectId: "B" })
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
    store().open({ kind: "network", path: "n1", projectId: "A" })
    store().splitRight("g1", "network:n1")
    store().close("g1", "network:n1")
    store().syncFromLocation({ desc: { kind: "network", path: "n1", projectId: "A" }, fields: {} })
    expect(store().projects).toBe(before)
    expect(keys()).toEqual([])
    expect(projectLocation(store())).toBe("/")
  })

  it("ignores a location addressing another project", () => {
    // A location for project B must never open its tab in project A, whatever
    // order the router effects happen to run in.
    store().setActiveProject("A")
    store().syncFromLocation({ desc: { kind: "network", path: "n1", projectId: "B" }, fields: {} })
    expect(keys()).toEqual([])

    store().syncFromLocation({ desc: { kind: "network", path: "n1", projectId: "A" }, fields: {} })
    expect(keys()).toEqual(["network:n1"])
  })

  it("clears the active project without dropping its tabs", () => {
    store().setActiveProject("A")
    store().open({ kind: "network", path: "n1", projectId: "A" })
    store().setActiveProject(null)
    expect(keys()).toEqual([])
    store().setActiveProject("A")
    expect(keys()).toEqual(["network:n1"])
  })
})

describe("redirect", () => {
  const store = () => useTabStore.getState()
  const run = (projectId: string): TabDescriptor => ({ kind: "run", runId: "r9", projectId })

  beforeEach(() => {
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            { id: "g1", entries: [entry(run("A"), { section: "execution" })], activeKey: "run:r9" },
          ],
          focusedGroupId: "g1",
        },
      },
      activeProjectId: "A",
      redirect: null,
    })
  })

  it("open on a foreign descriptor sets a push redirect and leaves the slices alone", () => {
    const before = store().projects
    store().open({ kind: "run", runId: "r2", projectId: "B" })
    expect(store().redirect).toEqual({ href: "/projects/B/runs/r2", replace: false })
    expect(store().projects).toBe(before)
  })

  it("relocate removes the entry and sets a replace redirect carrying the fields", () => {
    store().relocate("g1", "run:r9", "B")
    expect(store().redirect).toEqual({
      href: "/projects/B/runs/r9?section=execution",
      replace: true,
    })
    expect(groupsOf(store())[0].entries).toEqual([])
  })

  it("relocate is a no-op while a redirect is pending", () => {
    store().relocate("g1", "run:r9", "B")
    const pending = store().redirect
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            {
              id: "g1",
              entries: [entry({ kind: "run", runId: "r8", projectId: "A" })],
              activeKey: "run:r8",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    store().relocate("g1", "run:r8", "C")
    expect(store().redirect).toBe(pending)
    expect(groupsOf(store())[0].entries.map((e) => e.key)).toEqual(["run:r8"])
  })

  it("clearRedirect drops the field", () => {
    store().relocate("g1", "run:r9", "B")
    store().clearRedirect()
    expect(store().redirect).toBeNull()
  })
})

describe("dirty keys", () => {
  const A = { kind: "report", reportId: "r1", projectId: "p1" } as const
  const store = () => useTabStore.getState()
  beforeEach(() => {
    useTabStore.setState(useTabStore.getInitialState())
    store().setActiveProject("p1")
    store().open(A)
  })

  it("closing a dirty tab's last instance drops its key", () => {
    store().markDirty(tabKey(A))
    store().close("g1", tabKey(A))
    expect(store().dirty).toEqual({})
  })

  it("a key open in two groups stays dirty after one closes", () => {
    store().splitRight("g1", tabKey(A))
    store().markDirty(tabKey(A))
    store().close("g1", tabKey(A))
    expect(store().dirty[tabKey(A)]).toBe(true)
  })

  it("markDirty ignores a key open in no slice", () => {
    store().markDirty("report:gone")
    expect(store().dirty).toEqual({})
  })

  it("removeProject clears its keys", () => {
    store().markDirty(tabKey(A))
    store().removeProject("p1")
    expect(store().dirty).toEqual({})
  })

  it("is not persisted", () => {
    const partialize = useTabStore.persist.getOptions().partialize!
    expect(Object.keys(partialize(store()))).not.toContain("dirty")
  })
})

describe("openInBackground", () => {
  const store = () => useTabStore.getState()
  const net = (path: string, projectId = "p1"): TabDescriptor => ({
    kind: "network",
    path,
    projectId,
  })
  const seed = (groups: { id: string; keys: string[]; active: string | null }[], focused = "g1") =>
    useTabStore.setState({
      projects: {
        p1: {
          groups: groups.map((g) => ({
            id: g.id,
            entries: g.keys.map((k) => entry(net(k))),
            activeKey: g.active,
          })),
          focusedGroupId: focused,
        },
      },
      activeProjectId: "p1",
      redirect: null,
    })

  it("appends to the focused group without activating, with fields applied", () => {
    seed([
      { id: "g1", keys: ["n0"], active: "network:n0" },
      { id: "g2", keys: [], active: null },
    ])
    store().openInBackground(net("n1"), { section: "map" })
    const g = focusedGroup(store())
    expect(g.entries.map((e) => e.key)).toEqual(["network:n0", "network:n1"])
    expect(g.entries[1].state.fields.section).toBe("map")
    expect(g.activeKey).toBe("network:n0")
    expect(store().redirect).toBeNull()
  })

  it("leaves a key that is already open in any group as it was", () => {
    seed([
      { id: "g1", keys: ["n0"], active: "network:n0" },
      { id: "g2", keys: ["n1"], active: "network:n1" },
    ])
    const before = store().projects
    store().openInBackground(net("n1"), { section: "results" })
    expect(store().projects).toBe(before)
  })

  it("does nothing for a foreign project", () => {
    seed([{ id: "g1", keys: ["n0"], active: "network:n0" }])
    const before = store().projects
    store().openInBackground(net("n1", "other"), { section: "results" })
    expect(store().projects).toBe(before)
    expect(store().redirect).toBeNull()
  })

  it("activates the entry in a group with no active tab", () => {
    seed([{ id: "g1", keys: [], active: null }])
    store().openInBackground(net("n1"))
    expect(focusedGroup(store()).activeKey).toBe("network:n1")
  })

  it("keeps the mobile view", () => {
    seed([{ id: "g1", keys: ["n0"], active: "network:n0" }])
    useTabStore.setState({ frame: { ...store().frame, mobileView: "chat" } })
    store().openInBackground(net("n1"))
    expect(store().frame.mobileView).toBe("chat")
  })
})
