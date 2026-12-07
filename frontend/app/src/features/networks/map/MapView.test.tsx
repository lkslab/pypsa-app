/** The map section composed over a fake engine. */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasProps, Scene } from "@/components/map"
import type { ComponentDataResponse, MapGeoResponse } from "@/lib/api/types"
import {
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  NETWORK_ENTRY,
  renderApp,
  stubFetch,
} from "@/test/query-harness"
import { TabProvider, useTabStore, type TabEntry } from "@/workspace"
import MapView from "./MapView"

// `real` mounts the actual engine surface instead of the recording stand-in.
const canvas = vi.hoisted(() => ({
  props: null as (MapCanvasProps & { scene: Scene }) | null,
  real: false,
  webgl2: true,
}))

vi.mock("@/components/map", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/components/map")>()
  return {
    ...original,
    MapCanvas: (props: MapCanvasProps & { scene: Scene }) => {
      canvas.props = props
      if (canvas.real) return <original.MapCanvas {...props} />
      return <div data-testid="map-canvas">{props.children}</div>
    },
  }
})

vi.mock("@/components/map/webgl", () => ({ webgl2Available: () => canvas.webgl2 }))

const KEY = "network:n1"

const GEO: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  carrier: "AC",
  carriers: ["AC"],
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

/** The carrier table the colour registry reads on mount, empty so every carrier falls back to the palette. */
const CARRIERS: ComponentDataResponse = {
  component: "Carrier",
  attributes: {},
  columns: [],
  dtypes: {},
  index: [],
  data: [],
  limit: 500,
  offset: 0,
  total: 0,
}

let http: ReturnType<typeof stubFetch>

const stored = () =>
  useTabStore.getState().projects.p1.groups[0].entries.find((e) => e.key === KEY)!

function Harness() {
  const entry = useTabStore((s) => s.projects.p1.groups[0].entries.find((e) => e.key === KEY)!)
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <MapView projectId="p1" path="n1" />
    </TabProvider>
  )
}

async function setup(fields: TabEntry["state"]["fields"] = {}) {
  const entry: TabEntry = {
    key: KEY,
    desc: { kind: "network", path: "n1", projectId: "p1" },
    state: { fields, scratch: {} },
  }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" },
    },
  })
  renderApp(<Harness />, { stub: http })
  await waitFor(() => expect(canvas.props?.scene.points).toHaveLength(2))
}

beforeEach(() => {
  canvas.props = null
  canvas.real = false
  canvas.webgl2 = true
  useTabStore.setState(useTabStore.getInitialState())
  http = stubFetch()
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/projects/p1/networks/detail", {
    ...NETWORK_ENTRY,
    path: "n1",
    effective_role: "owner",
  })
  http.route("/api/v1/projects/p1/networks/map", GEO)
  http.route("/api/v1/projects/p1/networks/map/sources", EMPTY_MAP_SOURCES)
  http.route("/api/v1/projects/p1/networks/components/Carrier", CARRIERS)
})

describe("MapView", () => {
  it("still renders the tab with a notice in the map's place when the browser has no WebGL2", async () => {
    canvas.real = true
    canvas.webgl2 = false
    await setup()
    expect(await screen.findByText(/needs WebGL2/)).toBeInTheDocument()
    expect(canvas.props!.scene.points).toHaveLength(2)
  })

  it("keeps the map and shows a notice when the sources read fails", async () => {
    http.route("/api/v1/projects/p1/networks/map/sources", { detail: "Sources unavailable" }, 500)
    await setup()
    expect(await screen.findByText(/sources unavailable/i)).toBeInTheDocument()
    expect(canvas.props!.scene.points).toHaveLength(2)
  })

  it("keeps the map and shows a notice when a channel's values read fails", async () => {
    http.route("/api/v1/projects/p1/networks/map/sources", {
      statistics: {
        bus: [
          {
            name: "optimal_capacity",
            ref: "s:optimal_capacity",
            kind: "statistic",
            location: "statistic",
            dtype: "numeric",
            aggregation: "sum",
            default: null,
            signed: false,
            time_varying: false,
            unit: "MW",
            label: "Optimal capacity",
            description: null,
          },
        ],
      },
      attributes: {},
    })
    http.route("/api/v1/projects/p1/networks/map/values", { detail: "Values unavailable" }, 500)
    await setup()
    expect(await screen.findByText(/values unavailable/i)).toBeInTheDocument()
    expect(canvas.props!.scene.points).toHaveLength(2)
  })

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
    act(() =>
      canvas.props!.onViewport(
        { center: [1, 2], zoom: 5 },
        { west: 0, south: 0, east: 2, north: 4 },
      ),
    )
    expect(stored().state.fields).toEqual({ v: "1.000,2.000,5.0" })
  })

  it("passes a stored v back as the viewport", async () => {
    await setup({ v: "3.000,4.000,6.0" })
    expect(canvas.props!.viewport).toEqual({ center: [3, 4], zoom: 6 })
  })

  it("covers the canvas on z-raised when no bus has coordinates, under the widget frame", async () => {
    http.route("/api/v1/projects/p1/networks/map", {
      ...GEO,
      locations: { ...GEO.locations, name: [], bus: [], x: [], y: [], country: [], v_nom: [] },
    })
    const entry: TabEntry = {
      key: KEY,
      desc: { kind: "network", path: "n1", projectId: "p1" },
      state: { fields: {}, scratch: {} },
    }
    useTabStore.setState({
      activeProjectId: "p1",
      projects: {
        p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" },
      },
    })
    renderApp(<Harness />, { stub: http })
    const cover = await screen.findByText(/no buses with usable coordinates/i)
    expect(cover).toHaveClass("z-raised")
    const frame = cover.parentElement!.querySelector(".\\@container")!
    expect(frame).toHaveClass("z-raised")
    expect(cover.compareDocumentPosition(frame) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})
