import { afterEach, describe, expect, it } from "vitest"
import { viewContext } from "./view-context"
import { useTabStore } from "./store"
import type { TabEntry } from "./types"

const P = "p1"
const entry = (desc: TabEntry["desc"], key: string): TabEntry => ({
  key,
  desc,
  state: { fields: {}, scratch: {} },
})
const net = entry({ kind: "network", path: "a.nc", projectId: P }, "network:a.nc")
const rep1 = entry({ kind: "report", reportId: "r1", projectId: P }, "report:r1")
const rep2 = entry({ kind: "report", reportId: "r2", projectId: P }, "report:r2")
const run = entry({ kind: "run", runId: "u1", projectId: P }, "run:u1")

afterEach(() => useTabStore.setState({ projects: {}, activeProjectId: null }))

describe("viewContext", () => {
  it("is empty for a project without tabs", () => {
    expect(viewContext(P)).toEqual({ focused: null, open: [] })
  })

  it("caps the open list at the 50 the API accepts", () => {
    const many = Array.from({ length: 60 }, (_, i) =>
      entry({ kind: "report", reportId: `x${i}`, projectId: P }, `report:x${i}`),
    )
    useTabStore.setState({
      activeProjectId: P,
      projects: {
        [P]: {
          groups: [{ id: "g1", entries: many, activeKey: many[0].key }],
          focusedGroupId: "g1",
        },
      },
    })
    const ctx = viewContext(P)
    expect(ctx.focused).toEqual({ kind: "report", id: "x0" })
    expect(ctx.open).toHaveLength(50)
  })

  it("lists the focused active tab, then the rest left to right without duplicates", () => {
    useTabStore.setState({
      activeProjectId: P,
      projects: {
        [P]: {
          groups: [
            { id: "g1", entries: [net, rep2, run], activeKey: net.key },
            { id: "g2", entries: [rep1, rep2], activeKey: rep1.key },
          ],
          focusedGroupId: "g2",
        },
      },
    })
    expect(viewContext(P)).toEqual({
      focused: { kind: "report", id: "r1" },
      open: [
        { kind: "network", id: "a.nc" },
        { kind: "report", id: "r2" },
        { kind: "run", id: "u1" },
      ],
    })
  })
})
