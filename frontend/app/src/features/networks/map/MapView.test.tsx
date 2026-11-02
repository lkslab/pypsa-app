/** The map section composed over a fake engine. */
import { act, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasProps } from "@/components/map"
import { TooltipProvider } from "@/components/ui/tooltip"
import type { ComponentDataResponse, MapGeoResponse } from "@/lib/api/client"
import { EMPTY_MAP_GEO, EMPTY_MAP_SOURCES, VERSION, stubFetch, testQueryClient } from "@/test/query-harness"
import { TabProvider, useTabStore, type TabEntry } from "@/workspace"
import MapView from "./MapView"

const canvas = vi.hoisted(() => ({ props: null as MapCanvasProps | null }))

vi.mock("@/components/map", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/map")>()),
  MapCanvas: (props: MapCanvasProps) => {
    canvas.props = props
    return <div data-testid="map-canvas">{props.children}</div>
  },
}))

const KEY = "network:n1"

const GEO: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  carrier: "AC",
  carriers: ["AC"],
  locations: { name: ["A", "B"], bus: ["A", "B"], x: [0, 10], y: [0, 10], country: [null, null], v_nom: [null, null] },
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

/** The carrier table the colour registry reads on mount, empty so every carrier falls back to the palette. */
const CARRIERS: ComponentDataResponse = { component: "Carrier", columns: [], dtypes: {}, index: [], data: [], limit: 500, offset: 0, total: 0 }

const stored = () => useTabStore.getState().projects.p1.groups[0].entries.find((e) => e.key === KEY)!

function Harness() {
  const entry = useTabStore((s) => s.projects.p1.groups[0].entries.find((e) => e.key === KEY)!)
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <MapView projectId="p1" path="n1" />
    </TabProvider>
  )
}

async function setup(fields: TabEntry["state"]["fields"] = {}) {
  const entry: TabEntry = { key: KEY, desc: { kind: "network", path: "n1", projectId: "p1" }, state: { fields, scratch: {} } }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" } },
  })
  render(
    <MemoryRouter>
      <QueryClientProvider client={testQueryClient()}>
        <TooltipProvider>
          <Harness />
        </TooltipProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
  await waitFor(() => expect(canvas.props?.scene.points).toHaveLength(2))
}

beforeEach(() => {
  canvas.props = null
  useTabStore.setState(useTabStore.getInitialState())
  const http = stubFetch()
  http.route("/api/v1/version/", VERSION)
  http.route("/api/v1/projects/p1/networks/map", GEO)
  http.route("/api/v1/projects/p1/networks/map/sources", EMPTY_MAP_SOURCES)
  http.route("/api/v1/projects/p1/networks/components/Carrier", CARRIERS)
})

describe("MapView", () => {
  it("hands the engine one point per location, one line per edge, and the payload's bounds to fit", async () => {
    await setup()
    expect(canvas.props!.scene.points.map((p) => p.id)).toEqual(["A", "B"])
    expect(canvas.props!.scene.lines.map((l) => l.id)).toEqual(["Line:L1"])
    expect(canvas.props!.fitBounds).toEqual({ west: 0, south: 0, east: 10, north: 10 })
    expect(canvas.props!.viewport).toBeNull()
    expect(canvas.props!.mode).toBe("pan")
  })

  it("selects a picked bus, shows its inspector, and jumps to tables through the nav fields alone", async () => {
    await setup()
    act(() => canvas.props!.onPick({ kind: "point", id: "A" }, { shift: false }))
    expect(await screen.findByRole("button", { name: "Show in tables" })).toBeInTheDocument()
    expect(stored().state.scratch).toEqual({ map: { selection: ["A"] } })
    expect(canvas.props!.scene.points.find((p) => p.id === "A")!.ring).toBe(true)

    await userEvent.click(screen.getByRole("button", { name: "Show in tables" }))
    expect(stored().state.fields).toEqual({ section: "tables", component: "Bus", row: "A" })
    expect(stored().state.scratch).toEqual({ map: { selection: ["A"] } })
  })

  it("writes the reported camera to v", async () => {
    await setup()
    act(() => canvas.props!.onViewport({ center: [1, 2], zoom: 5 }, { west: 0, south: 0, east: 2, north: 4 }))
    expect(stored().state.fields).toEqual({ v: "1.000,2.000,5.0" })
  })

  it("passes a stored v back as the viewport", async () => {
    await setup({ v: "3.000,4.000,6.0" })
    expect(canvas.props!.viewport).toEqual({ center: [3, 4], zoom: 6 })
  })
})
