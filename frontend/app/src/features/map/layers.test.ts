import type { Layer } from "@deck.gl/core"
import { describe, expect, it } from "vitest"
import type { MapGeoResponse } from "@/lib/api/client"
import { branchColor, branchKeys, buildLayers, type LayerOptions } from "./layers"

/** A layer's props, untyped, since the test fixtures reach into accessors `Layer`'s own type erases. */
const props = (layer: Layer): Record<string, unknown> => layer.props as unknown as Record<string, unknown>

/**
 * A square of four locations (A, B, C, D) joined by one edge of each branch
 * kind, a Line, a Transformer, a carrier-carrying Link and a DC Link.
 */
const geo: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["A", "B", "C", "D"],
    bus: ["A", "B", "C", "D"],
    x: [0, 10, 10, 0],
    y: [0, 0, 10, 10],
    country: [null, null, null, null],
    v_nom: [null, null, null, null],
  },
  edges: {
    name: ["L_AB", "T_BC", "K_CD_h2", "K_DA_dc"],
    component: ["Line", "Transformer", "Link", "Link"],
    carrier: [null, null, "H2", "DC"],
    loc0: ["A", "B", "C", "D"],
    loc1: ["B", "C", "D", "A"],
    x0: [0, 10, 10, 0],
    y0: [0, 0, 10, 10],
    x1: [10, 10, 0, 0],
    y1: [0, 10, 10, 0],
    capacity: [5, null, 10, 2],
    length: [10, 5, 5, 10],
  },
}

const colorFor = (c: string): string => ({ AC: "#3366ff", H2: "#00ff00" })[c] ?? "gray"

const baseOptions: LayerOptions = {
  selection: new Set(),
  hidden: new Set(),
  dim: false,
  colorFor,
  isDark: false,
}

describe("branchKeys", () => {
  it("lists every distinct component:carrier key with its count", () => {
    expect(branchKeys(geo)).toEqual([
      { key: "Line:", component: "Line", carrier: null, count: 1 },
      { key: "Transformer:", component: "Transformer", carrier: null, count: 1 },
      { key: "Link:H2", component: "Link", carrier: "H2", count: 1 },
      { key: "Link:DC", component: "Link", carrier: "DC", count: 1 },
    ])
  })
})

describe("branchColor", () => {
  it("colours a Line rosybrown regardless of carrier", () => {
    expect(branchColor("Line", null, colorFor)).toBe("rosybrown")
  })

  it("colours a Transformer orange regardless of carrier", () => {
    expect(branchColor("Transformer", "whatever", colorFor)).toBe("orange")
  })

  it("colours a carrier-less, empty-carrier or DC Link darkseagreen", () => {
    expect(branchColor("Link", null, colorFor)).toBe("darkseagreen")
    expect(branchColor("Link", "", colorFor)).toBe("darkseagreen")
    expect(branchColor("Link", "DC", colorFor)).toBe("darkseagreen")
  })

  it("colours any other Link by its carrier", () => {
    expect(branchColor("Link", "H2", colorFor)).toBe(colorFor("H2"))
  })
})

describe("buildLayers", () => {
  it("returns exactly the edges, locations and selected-ring layers, in order", () => {
    const layers = buildLayers(geo, baseOptions)
    expect(layers.map((l) => l.id)).toEqual(["edges", "locations", "selected"])
  })

  it("carries one edge row per payload edge when nothing is hidden", () => {
    const [edges] = buildLayers(geo, baseOptions)
    expect((edges.props.data as unknown[]).length).toBe(geo.edges.name.length)
  })

  it("drops the edges of a hidden branch key", () => {
    const hidden = new Set(["Line:"])
    const [edges] = buildLayers(geo, { ...baseOptions, hidden })
    const rows = edges.props.data as { name: string }[]
    expect(rows).toHaveLength(3)
    expect(rows.some((r) => r.name === "L_AB")).toBe(false)
    // the caller's set is read, never written
    expect(hidden).toEqual(new Set(["Line:"]))
  })

  it("widths the max-capacity edge at 4px and a capacity-less edge at 1px", () => {
    const [edges] = buildLayers(geo, baseOptions)
    const rows = edges.props.data as { name: string; capacity: number | null }[]
    const getWidth = props(edges).getWidth as (d: { capacity: number | null }) => number
    const atMax = rows.find((r) => r.name === "K_CD_h2")! // capacity 10, the max in this fixture
    const nullCap = rows.find((r) => r.name === "T_BC")!
    expect(getWidth(atMax)).toBe(4)
    expect(getWidth(nullCap)).toBe(1)
  })

  it("holds exactly the selected locations in the selected-ring layer", () => {
    const selection = new Set(["B", "D"])
    const [, , selected] = buildLayers(geo, { ...baseOptions, selection })
    const rows = selected.props.data as { name: string }[]
    expect(rows.map((r) => r.name)).toEqual(["B", "D"])
  })

  it("keeps a selected location and an edge touching it at full alpha", () => {
    const selection = new Set(["A"])
    const [edges, locations] = buildLayers(geo, { ...baseOptions, selection })
    const edgeRows = edges.props.data as { name: string }[]
    const getEdgeColor = props(edges).getColor as (d: { name: string }) => number[]
    const locRows = locations.props.data as { name: string }[]
    const getFillColor = props(locations).getFillColor as (d: { name: string }) => number[]

    const touching = edgeRows.find((r) => r.name === "L_AB")! // A-B
    const untouched = edgeRows.find((r) => r.name === "T_BC")! // B-C
    expect(getEdgeColor(touching)[3]).toBe(255)
    expect(getEdgeColor(untouched)[3]).toBe(89)

    const selected = locRows.find((r) => r.name === "A")!
    const other = locRows.find((r) => r.name === "B")!
    expect(getFillColor(selected)[3]).toBe(255)
    expect(getFillColor(other)[3]).toBe(89)
  })

  it("fills locations with the served carrier's colour from colorFor", () => {
    const [, locations] = buildLayers(geo, baseOptions)
    const locRows = locations.props.data as { name: string }[]
    const getFillColor = props(locations).getFillColor as (d: { name: string }) => number[]
    // geo.carrier is "AC", colorFor("AC") is "#3366ff"
    expect(getFillColor(locRows[0]).slice(0, 3)).toEqual([0x33, 0x66, 0xff])
  })

  it("gives every location a constant 5px radius, as a row accessor", () => {
    const [, locations, selected] = buildLayers(geo, baseOptions)
    expect(typeof props(locations).getRadius).toBe("function")
    expect((props(locations).getRadius as (d: unknown) => number)({})).toBe(5)
    expect((props(selected).getRadius as (d: unknown) => number)({})).toBe(5)
  })
})
