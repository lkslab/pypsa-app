/**
 * The layer hook under a zoom gesture: only the pie and flow layers rebuild
 * when zoom steps, while the edge, dot and selection layers keep their data
 * identity, so deck.gl never re-diffs them mid-gesture. Every other input is
 * hoisted to module scope so zoom is the only identity that changes.
 */
import { renderHook } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { Layer } from "@deck.gl/core"
import type { MapGeoResponse, SourceEntry } from "@/lib/api/client"
import type { ChannelResolution } from "./encoding"
import { useMapLayers } from "./use-map-layers"
import type { MapEncoding } from "./use-map-encoding"
import type { MapTables } from "./use-map-tables"

/** Two located buses joined by one Line: A carries a wedge, B stays a zero-total dot, A is selected. */
const geo: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["A", "B"],
    bus: ["A", "B"],
    x: [0, 10],
    y: [0, 0],
    country: [null, null],
    v_nom: [null, null],
  },
  edges: {
    name: ["L_AB"],
    component: ["Line"],
    carrier: [null],
    loc0: ["A"],
    loc1: ["B"],
    x0: [0],
    y0: [0],
    x1: [10],
    y1: [0],
    length: [10],
    geometry: [null],
  },
}

const tables: MapTables = {
  busTable: { bus: ["A"], carrier: ["wind"], value: [10] },
  busColorTable: undefined,
  branchTable: { component: ["Line"], name: ["L_AB"], value: [5] },
  branchColorTable: undefined,
  flowTable: { component: ["Line"], name: ["L_AB"], value: [3] },
  error: null,
}

const entry: SourceEntry = {
  aggregation: "sum",
  default: null,
  dtype: "numeric",
  location: "statistic",
  name: "p_nom",
  ref: "s:p_nom",
  kind: "statistic",
  signed: false,
  time_varying: false,
  unit: "MW",
}
const active = (name: string): ChannelResolution => ({
  state: "active",
  ref: { kind: "statistic", name },
  entry: { ...entry, name, ref: `s:${name}` },
})
const OFF: ChannelResolution = { state: "off" }

const encodingBase: MapEncoding = {
  resolutions: { size: active("p_nom"), buscolor: OFF, width: OFF, branchcolor: OFF, flow: OFF },
  pie: true,
  split: false,
  scale: 1,
  grouped: true,
  mono: false,
  splitActive: false,
  busColormap: "viridis",
  branchColormap: "viridis",
  timeVarying: false,
  flowAvailable: true,
  flowOn: false,
  onChannel: () => {},
  onFlow: () => {},
  onPie: () => {},
  onSplit: () => {},
  onScale: () => {},
  onBusColormap: () => {},
  onBranchColormap: () => {},
}
const encodingFlowOn: MapEncoding = {
  ...encodingBase,
  flowOn: true,
  resolutions: { ...encodingBase.resolutions, flow: active("flow") },
}

const selectionArgs = {
  selection: new Set(["A"]),
  selectedBranch: null,
  hidden: new Set<string>(),
  hiddenCarriers: new Set<string>(),
}

const colorFor = (): string => "#3366ff"
const nameFor = (c: string): string => c

function renderLayers(encoding: MapEncoding) {
  return renderHook(
    ({ zoom, mapGeneration }: { zoom: number; mapGeneration: number }) =>
      useMapLayers({
        geo,
        tables,
        encoding,
        selection: selectionArgs,
        mode: "pan",
        pathGeometry: false,
        zoom,
        viewBounds: null,
        mapGeneration,
        isDark: false,
        colorFor,
        nameFor,
      }),
    { initialProps: { zoom: 4, mapGeneration: 1 } },
  )
}

const byId = (layers: Layer[], id: string): Layer => layers.find((l) => l.id === id)!

describe("useMapLayers across a recreated map", () => {
  it("rebuilds every layer instance when the map generation advances", () => {
    const { result, rerender } = renderLayers(encodingFlowOn)
    const before = result.current.layers
    rerender({ zoom: 4, mapGeneration: 1 })
    expect(result.current.layers).toBe(before)
    rerender({ zoom: 4, mapGeneration: 2 })
    for (const id of ["edges", "dots", "selected", "pies", "flows"]) {
      expect(byId(result.current.layers, id)).not.toBe(byId(before, id))
    }
  })
})

describe("useMapLayers under a zoom gesture", () => {
  it("keeps edge, dot and selection data identical across every 0.1 step while pies and flows rebuild", () => {
    const { result, rerender } = renderLayers(encodingFlowOn)
    let prev = result.current.layers
    for (let step = 41; step <= 60; step++) {
      rerender({ zoom: step / 10, mapGeneration: 1 })
      const next = result.current.layers
      for (const id of ["edges", "dots", "selected"]) {
        expect(byId(next, id).props.data).toBe(byId(prev, id).props.data)
      }
      expect(byId(next, "pies").props.data).not.toBe(byId(prev, "pies").props.data)
      expect(byId(next, "flows").props.data).not.toBe(byId(prev, "flows").props.data)
      prev = next
    }
  })

  it("builds no flows layer with the flow channel off, and zoom still leaves base layers untouched", () => {
    const { result, rerender } = renderLayers(encodingBase)
    expect(result.current.layers.map((l) => l.id)).toEqual(["edges", "pies", "dots", "selected"])
    const before = result.current.layers
    rerender({ zoom: 4.1, mapGeneration: 1 })
    expect(result.current.layers.map((l) => l.id)).toEqual(["edges", "pies", "dots", "selected"])
    expect(byId(result.current.layers, "edges").props.data).toBe(byId(before, "edges").props.data)
  })
})
