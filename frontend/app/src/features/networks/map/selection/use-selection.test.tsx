/** The selection hook's writes land on the right tier. */
import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasHandle, Viewport } from "@/components/map"
import type { MapGeoResponse } from "@/lib/api/types"
import { EMPTY_MAP_GEO } from "@/test/query-harness"
import { TabProvider, useTabStore, type TabEntry } from "@/workspace"
import type { MapGlyphs } from "../glyphs/glyphs"
import { useSelection } from "./use-selection"

const KEY = "network:n1"
const NET: TabEntry = {
  key: KEY,
  desc: { kind: "network", path: "n1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}

const geo: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  locations: {
    name: ["A", "B"],
    bus: ["A", "B"],
    x: [0, 10],
    y: [0, 10],
    country: [null, null],
    v_nom: [null, null],
  },
  edges: {
    name: ["L1"],
    component: ["Line"],
    carrier: [null],
    loc0: ["A"],
    loc1: ["B"],
    x0: [0],
    y0: [0],
    x1: [10],
    y1: [10],
    length: [1],
    geometry: [null],
  },
}

const glyphs: MapGlyphs = {
  buses: [
    {
      id: "A",
      index: 0,
      location: "A",
      bus: "A",
      position: [0, 0],
      total: 1,
      wedges: [],
      negTotal: 0,
      negWedges: [],
    },
    {
      id: "B",
      index: 1,
      location: "B",
      bus: "B",
      position: [10, 10],
      total: 1,
      wedges: [],
      negTotal: 0,
      negWedges: [],
    },
  ],
  branchValues: null,
  flowValues: null,
  busColorValues: null,
  branchColorValues: null,
  carriers: [],
}

const stored = () =>
  useTabStore.getState().projects.p1.groups[0].entries.find((e) => e.key === KEY)!

function Live({ children }: { children: ReactNode }) {
  const entry = useTabStore((s) => s.projects.p1.groups[0].entries.find((e) => e.key === KEY)!)
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

const renderSelection = (viewport: Viewport | null = null) => {
  const handle: MapCanvasHandle = { fit: vi.fn(), flyTo: vi.fn() }
  const hook = renderHook(
    () => useSelection({ geo, glyphs, canvas: { current: handle }, viewport }),
    { wrapper: Live },
  )
  return { ...hook, handle }
}

beforeEach(() => {
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.setState({
    projects: {
      p1: { groups: [{ id: "g1", entries: [NET], activeKey: KEY }], focusedGroupId: "g1" },
    },
    activeProjectId: "p1",
  })
})

describe("useSelection", () => {
  it("starts in pan mode and stores a point pick as the selection, shift adding to it", () => {
    const { result } = renderSelection()
    expect(result.current.mode).toBe("pan")
    act(() => result.current.onPick({ kind: "point", id: "A" }, { shift: false }))
    expect(stored().state.scratch).toEqual({ map: { selection: ["A"] } })
    act(() => result.current.onPick({ kind: "point", id: "B" }, { shift: true }))
    expect(result.current.selection).toEqual(new Set(["A", "B"]))
    expect(result.current.inspectorTarget).toEqual({ kind: "set", locations: ["A", "B"] })
    act(() => result.current.onPick(null, { shift: false }))
    expect(result.current.selectionCount).toBe(0)
  })

  it("stores a line pick as the branch and clears the locations", () => {
    const { result } = renderSelection()
    act(() => result.current.onPick({ kind: "point", id: "A" }, { shift: false }))
    act(() => result.current.onPick({ kind: "line", id: "Line:L1" }, { shift: false }))
    expect(stored().state.scratch).toEqual({ map: { selection: [], branch: "Line:L1" } })
    expect(result.current.inspectorTarget).toEqual({ kind: "branch", index: 0 })
  })

  it("ignores a pick of an id the payload lacks", () => {
    const { result } = renderSelection()
    act(() => result.current.onPick({ kind: "point", id: "nope" }, { shift: false }))
    expect(stored().state.scratch).toEqual({})
  })

  it("selects the buses a lasso polygon catches", () => {
    const { result } = renderSelection()
    act(() =>
      result.current.onLasso(
        [
          [-1, -1],
          [1, -1],
          [1, 1],
          [-1, 1],
        ],
        { shift: false },
      ),
    )
    expect(result.current.selection).toEqual(new Set(["A"]))
  })

  it("resolves a hover to the section's target with the pointer offset", () => {
    const { result } = renderSelection()
    const pick = { kind: "line", id: "Line:L1" } as const
    act(() => result.current.onHover({ pick, picks: [pick], x: 3, y: 4 }))
    expect(result.current.hover).toEqual({ target: { kind: "edge", index: 0 }, x: 3, y: 4 })
    act(() => result.current.onHover(null))
    expect(result.current.hover).toBeNull()
  })

  it("flies the canvas to a search pick, no closer than zoom 7, and selects it", () => {
    const { result, handle } = renderSelection()
    act(() => result.current.search.onQuery("b"))
    expect(result.current.search.hits).toEqual(["B"])
    act(() => result.current.search.onPick("B"))
    expect(handle.flyTo).toHaveBeenCalledWith([10, 10], 7)
    expect(result.current.selection).toEqual(new Set(["B"]))

    const zoomed = renderSelection({ center: [0, 0], zoom: 9 })
    act(() => zoomed.result.current.search.onPick("B"))
    expect(zoomed.handle.flyTo).toHaveBeenCalledWith([10, 10], 9)
  })

  it("shows a row in tables by writing exactly section, component and row", () => {
    const { result } = renderSelection()
    act(() => result.current.onShowInTables("Generator", "gen1"))
    expect(stored().state.fields).toEqual({
      section: "tables",
      component: "Generator",
      row: "gen1",
    })
    expect(stored().state.scratch).toEqual({})
  })
})
