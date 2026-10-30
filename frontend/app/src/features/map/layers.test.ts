import type { Layer } from "@deck.gl/core"
import { LineLayer, PathLayer } from "@deck.gl/layers"
import { describe, expect, it } from "vitest"
import type { MapGeoResponse } from "@/lib/api/client"
import { NULL_RGB } from "./color-scale"
import { MAX_RADIUS_PX, MAX_WIDTH_PX, radiusFor } from "./glyphs"
import { branchColor, branchKeys, buildLayers, type LayerInputs } from "./layers"
import type { BusGlyph } from "./model"

/** A layer's props, untyped, since the test fixtures reach into accessors `Layer`'s own type erases. */
const props = (layer: Layer): Record<string, unknown> => layer.props as unknown as Record<string, unknown>

/**
 * A square of four locations (A, B, C, D) joined by one edge of each branch
 * kind, a Line, a Transformer, a carrier-carrying Link and a DC Link.
 */
/** Per-edge test values, aligned with `geo.edges`. */
const CAPACITY: (number | null)[] = [5, null, 10, 2]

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
    length: [10, 5, 5, 10],
    geometry: [null, null, null, null],
  },
}

const colorFor = (c: string): string => ({ AC: "#3366ff", wind: "#112233", solar: "#445566" })[c] ?? "gray"

function glyph(overrides: Partial<BusGlyph>): BusGlyph {
  return { index: 0, location: "A", bus: "A", x: 0, y: 0, total: 0, wedges: [], negTotal: 0, negWedges: [], ...overrides }
}

const baseInputs: LayerInputs = {
  geo,
  glyphs: [],
  branchValues: CAPACITY,
  maxTotal: 0,
  scale: 1,
  zoom: 4,
  selection: new Set(),
  selectedBranch: null,
  hidden: new Set(),
  dim: false,
  colorFor,
  isDark: false,
  split: false,
  flowValues: null,
  mono: false,
  busColorRgb: null,
  edgeColorRgb: null,
  pathGeometry: false,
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
  it("returns exactly the edges, pies, dots and selected layers, in order", () => {
    const layers = buildLayers(baseInputs)
    expect(layers.map((l) => l.id)).toEqual(["edges", "pies", "dots", "selected"])
  })

  it("splits a two-wedge glyph into two pie rows sharing the boundary angle, in carrier colours", () => {
    const wedgeGlyph = glyph({ total: 10, wedges: [{ carrier: "wind", value: 6 }, { carrier: "solar", value: 4 }] })
    const [, pies] = buildLayers({ ...baseInputs, glyphs: [wedgeGlyph], maxTotal: 10 })
    const rows = pies.props.data as { i: number; carrier: string; polygon: [number, number][] }[]
    expect(rows).toHaveLength(2)
    expect(rows.map((r) => r.carrier)).toEqual(["wind", "solar"])

    // the wind wedge's last arc point and the solar wedge's first arc point
    // sit at the same angle, so they land on the same coordinate
    const windLast = rows[0]!.polygon.at(-2)!
    const solarFirst = rows[1]!.polygon[1]!
    expect(windLast[0]).toBeCloseTo(solarFirst[0])
    expect(windLast[1]).toBeCloseTo(solarFirst[1])

    const getFillColor = props(pies).getFillColor as (d: { i: number; carrier: string }) => number[]
    expect(getFillColor(rows[0]!).slice(0, 3)).toEqual([0x11, 0x22, 0x33])
    expect(getFillColor(rows[1]!).slice(0, 3)).toEqual([0x44, 0x55, 0x66])
  })

  it("puts a zero-total glyph's row in dots, not pies", () => {
    const zeroGlyph = glyph({ total: 0, wedges: [] })
    const [, pies, dots] = buildLayers({ ...baseInputs, glyphs: [zeroGlyph], maxTotal: 10 })
    expect((pies.props.data as unknown[]).length).toBe(0)
    expect((dots.props.data as unknown[]).length).toBe(1)
  })

  it("resolves a carrier's CSS named colour to its true RGB, not the grey fallback", () => {
    const namedColorFor = (c: string): string => ({ solar: "red", wind: "blue", gas: "purple" })[c] ?? "gray"
    const redGlyph = glyph({ total: 10, wedges: [{ carrier: "solar", value: 10 }] })
    const blueGlyph = glyph({ index: 1, total: 10, wedges: [{ carrier: "wind", value: 10 }] })
    const purpleGlyph = glyph({ index: 2, total: 10, wedges: [{ carrier: "gas", value: 10 }] })
    const [, pies] = buildLayers({
      ...baseInputs,
      glyphs: [redGlyph, blueGlyph, purpleGlyph],
      maxTotal: 10,
      colorFor: namedColorFor,
    })
    const rows = pies.props.data as { i: number; carrier: string }[]
    const getFillColor = props(pies).getFillColor as (d: { i: number; carrier: string }) => number[]
    expect(getFillColor(rows.find((r) => r.carrier === "solar")!).slice(0, 3)).toEqual([255, 0, 0])
    expect(getFillColor(rows.find((r) => r.carrier === "wind")!).slice(0, 3)).toEqual([0, 0, 255])
    expect(getFillColor(rows.find((r) => r.carrier === "gas")!).slice(0, 3)).toEqual([128, 0, 128])
  })

  it("falls back to grey for an unparseable colour string", () => {
    const bogusColorFor = (): string => "not-a-real-colour"
    const bogusGlyph = glyph({ total: 10, wedges: [{ carrier: "mystery", value: 10 }] })
    const [, pies] = buildLayers({ ...baseInputs, glyphs: [bogusGlyph], maxTotal: 10, colorFor: bogusColorFor })
    const rows = pies.props.data as { i: number; carrier: string }[]
    const getFillColor = props(pies).getFillColor as (d: { i: number; carrier: string }) => number[]
    expect(getFillColor(rows[0]!).slice(0, 3)).toEqual([128, 128, 128])
  })

  it("dims an unselected pie wedge to ALPHA_DIM and keeps a selected one at ALPHA_FULL, while a selection is active", () => {
    const selected = glyph({ index: 0, location: "A", total: 10, wedges: [{ carrier: "wind", value: 10 }] })
    const other = glyph({ index: 1, location: "B", total: 10, wedges: [{ carrier: "wind", value: 10 }] })
    const [, pies] = buildLayers({ ...baseInputs, glyphs: [selected, other], maxTotal: 10, selection: new Set(["A"]) })
    const rows = pies.props.data as { i: number; carrier: string }[]
    const getColor = props(pies).getFillColor as (d: { i: number; carrier: string }) => number[]
    expect(getColor(rows.find((r) => r.i === 0)!)[3]).toBe(255) // ALPHA_FULL
    expect(getColor(rows.find((r) => r.i === 1)!)[3]).toBe(89) // ALPHA_DIM
  })

  it("dims an unselected zero-total dot to ALPHA_DIM and keeps a selected one at ALPHA_FULL, while a selection is active", () => {
    const selected = glyph({ index: 0, location: "C", total: 0, wedges: [] })
    const other = glyph({ index: 1, location: "D", total: 0, wedges: [] })
    const [, , dots] = buildLayers({ ...baseInputs, glyphs: [selected, other], selection: new Set(["C"]) })
    const rows = dots.props.data as { i: number }[]
    const getColor = props(dots).getFillColor as (d: { i: number }) => number[]
    expect(getColor(rows.find((r) => r.i === 0)!)[3]).toBe(255) // ALPHA_FULL
    expect(getColor(rows.find((r) => r.i === 1)!)[3]).toBe(89) // ALPHA_DIM
  })

  it("drops the edges of a hidden branch key", () => {
    const hidden = new Set(["Line:"])
    const [edges] = buildLayers({ ...baseInputs, hidden })
    const rows = edges.props.data as { i: number }[]
    expect(rows).toHaveLength(3)
    expect(rows.some((r) => geo.edges.name[r.i] === "L_AB")).toBe(false)
    // the caller's set is read, never written
    expect(hidden).toEqual(new Set(["Line:"]))
  })

  it("fills every bus glyph with the theme foreground colour, ignoring carriers, when mono", () => {
    const windGlyph = glyph({ index: 0, total: 10, wedges: [{ carrier: "wind", value: 10 }] })
    const solarGlyph = glyph({ index: 1, total: 10, wedges: [{ carrier: "solar", value: 10 }] })
    const [, pies] = buildLayers({ ...baseInputs, glyphs: [windGlyph, solarGlyph], maxTotal: 10, mono: true })
    const rows = pies.props.data as { i: number; carrier: string }[]
    const getFillColor = props(pies).getFillColor as (d: { i: number; carrier: string }) => number[]
    // FOREGROUND_LIGHT (isDark: false), regardless of each glyph's own carrier colour
    expect(getFillColor(rows.find((r) => r.carrier === "wind")!).slice(0, 3)).toEqual([10, 10, 10])
    expect(getFillColor(rows.find((r) => r.carrier === "solar")!).slice(0, 3)).toEqual([10, 10, 10])
  })

  it("widths edges by sqrt of value over the max, min 1px, scaled by `scale`", () => {
    const [edges] = buildLayers(baseInputs)
    const rows = edges.props.data as { i: number; value: number | null }[]
    const getWidth = props(edges).getWidth as (d: { i: number; value: number | null }) => number
    const atMax = rows.find((r) => geo.edges.name[r.i] === "K_CD_h2")! // capacity 10, the max in this fixture
    const nullCap = rows.find((r) => geo.edges.name[r.i] === "T_BC")!
    expect(getWidth(atMax)).toBeCloseTo(8) // MAX_WIDTH_PX * sqrt(10/10)
    expect(getWidth(nullCap)).toBe(1)

    const [scaledEdges] = buildLayers({ ...baseInputs, scale: 2 })
    const scaledRows = scaledEdges.props.data as { i: number; value: number | null }[]
    const getScaledWidth = props(scaledEdges).getWidth as (d: { i: number; value: number | null }) => number
    const scaledAtMax = scaledRows.find((r) => geo.edges.name[r.i] === "K_CD_h2")!
    expect(getScaledWidth(scaledAtMax)).toBeCloseTo(16)
  })

  it("keeps the selected branch at full alpha and widens it by 2px, even while dimmed", () => {
    const selectedBranch = { component: "Line", name: "L_AB" }
    const [edges] = buildLayers({ ...baseInputs, dim: true, selectedBranch })
    const rows = edges.props.data as { i: number; value: number | null }[]
    const getColor = props(edges).getColor as (d: { i: number }) => number[]
    const getWidth = props(edges).getWidth as (d: { i: number; value: number | null }) => number

    const selectedRow = rows.find((r) => geo.edges.name[r.i] === "L_AB")!
    const otherRow = rows.find((r) => geo.edges.name[r.i] === "T_BC")!
    expect(getColor(selectedRow)[3]).toBe(255)
    expect(getColor(otherRow)[3]).toBe(89)
    // capacity 5, max 10: MAX_WIDTH_PX * sqrt(5/10) + 2
    expect(getWidth(selectedRow)).toBeCloseTo(8 * Math.sqrt(0.5) + 2)
  })

  it("rings a selected glyph at radiusFor(total, maxTotal, MAX_RADIUS_PX * scale) + 2", () => {
    const selected = glyph({ index: 2, location: "C", total: 10 })
    const other = glyph({ index: 3, location: "D", total: 4 })
    const [, , , selectedLayer] = buildLayers({
      ...baseInputs,
      glyphs: [selected, other],
      maxTotal: 10,
      selection: new Set(["C"]),
    })
    const rows = selectedLayer.props.data as { i: number; radius: number }[]
    expect(rows).toHaveLength(1)
    expect(rows[0]!.radius).toBeCloseTo(radiusFor(10, 10, MAX_RADIUS_PX) + 2)
  })

  it("draws a split glyph's positive carriers as upper wedges and negative as lower, both starting at 3 o'clock", () => {
    const splitGlyph = glyph({
      total: 10,
      wedges: [{ carrier: "wind", value: 10 }],
      negTotal: 4,
      negWedges: [{ carrier: "gas", value: 4 }],
    })
    const [, pies] = buildLayers({ ...baseInputs, glyphs: [splitGlyph], maxTotal: 10, split: true })
    const rows = pies.props.data as { carrier: string; polygon: [number, number][] }[]
    expect(rows.map((r) => r.carrier)).toEqual(["wind", "gas"])
    const windStart = rows[0]!.polygon[1]! // polygon[0] is the center, [1] the arc's first point
    const gasStart = rows[1]!.polygon[1]!
    expect(windStart[1]).toBeCloseTo(splitGlyph.y)
    expect(gasStart[1]).toBeCloseTo(splitGlyph.y)
    expect(windStart[0]).toBeGreaterThan(splitGlyph.x)
    expect(gasStart[0]).toBeGreaterThan(splitGlyph.x)
  })

  it("never draws a lower wedge for an unsplit glyph even when negWedges is populated", () => {
    const splitGlyph = glyph({
      total: 10,
      wedges: [{ carrier: "wind", value: 10 }],
      negTotal: 4,
      negWedges: [{ carrier: "gas", value: 4 }],
    })
    const [, pies] = buildLayers({ ...baseInputs, glyphs: [splitGlyph], maxTotal: 10, split: false })
    const rows = pies.props.data as { carrier: string }[]
    expect(rows.map((r) => r.carrier)).toEqual(["wind"])
  })

  it("keeps a glyph with only a negative (split) total out of dots", () => {
    const negOnly = glyph({ total: 0, wedges: [], negTotal: 5, negWedges: [{ carrier: "gas", value: 5 }] })
    const [, pies, dots] = buildLayers({ ...baseInputs, glyphs: [negOnly], maxTotal: 10, split: true })
    expect((dots.props.data as unknown[]).length).toBe(0)
    expect((pies.props.data as unknown[]).length).toBe(1)
  })

  it("adds no flows layer when flowValues is null", () => {
    const layers = buildLayers({ ...baseInputs, flowValues: null })
    expect(layers.map((l) => l.id)).not.toContain("flows")
  })

  it("inserts the flows layer between edges and pies when flowValues is set", () => {
    const layers = buildLayers({ ...baseInputs, flowValues: CAPACITY })
    expect(layers.map((l) => l.id)).toEqual(["edges", "flows", "pies", "dots", "selected"])
  })

  it("adds a pickable triangle per nonzero edge, tip toward loc1 for positive and loc0 for negative", () => {
    const flowValues = [5, -5, 0, null] // aligned with geo.edges: L_AB, T_BC, K_CD_h2, K_DA_dc
    const layers = buildLayers({ ...baseInputs, flowValues })
    const flowsLayer = layers.find((l) => l.id === "flows")!
    const rows = flowsLayer.props.data as { i: number; polygon: [number, number][] }[]
    // only the two nonzero edges (L_AB positive, T_BC negative) produce a triangle
    expect(rows).toHaveLength(2)
    const posRow = rows.find((r) => geo.edges.name[r.i] === "L_AB")!
    const negRow = rows.find((r) => geo.edges.name[r.i] === "T_BC")!
    // L_AB runs A(0,0) -> B(10,0): positive flow points toward loc1 (B), tip x beyond the midpoint
    const posMidX = (geo.edges.x0[posRow.i]! + geo.edges.x1[posRow.i]!) / 2
    expect(posRow.polygon[0]![0]).toBeGreaterThan(posMidX)
    // T_BC runs B(10,0) -> C(10,10): negative flow points toward loc0 (B), tip y below the midpoint
    const negMidY = (geo.edges.y0[negRow.i]! + geo.edges.y1[negRow.i]!) / 2
    expect(negRow.polygon[0]![1]).toBeLessThan(negMidY)
    expect((flowsLayer.props as { pickable: boolean }).pickable).toBe(true)
  })

  it("widths edges by the absolute value unconditionally, scaled against the max absolute branch value", () => {
    const values = [5, -8, null, 3]
    const [edges] = buildLayers({ ...baseInputs, branchValues: values })
    const rows = edges.props.data as { i: number; value: number | null }[]
    const getWidth = props(edges).getWidth as (d: { i: number; value: number | null }) => number
    const row = rows.find((r) => geo.edges.name[r.i] === "T_BC")! // value -8, max |value| is 8
    expect(getWidth(row)).toBeCloseTo(MAX_WIDTH_PX) // MAX_WIDTH_PX * sqrt(8/8)
  })

  it("drops the flow arrow of a hidden branch key too, same filter as the edges layer", () => {
    const hidden = new Set(["Line:"])
    const flowValues = [5, -5, 3, 2] // L_AB (hidden), T_BC, K_CD_h2, K_DA_dc, all nonzero
    const [, flowsLayer] = buildLayers({ ...baseInputs, hidden, flowValues }) as [Layer, Layer]
    const rows = flowsLayer.props.data as { i: number }[]
    expect(rows.some((r) => geo.edges.name[r.i] === "L_AB")).toBe(false)
    expect(rows).toHaveLength(3)
  })

  it("scales the flow arrows against flowValues' own max, independent of the branchValues width scale", () => {
    // branchValues' max magnitude is 3 (unrelated small width scale), flowValues' max magnitude is 20
    const [, flowsLayer] = buildLayers({
      ...baseInputs,
      branchValues: [3, null, 1, 2],
      flowValues: [10, -20, null, 0],
    }) as [Layer, Layer]
    expect(flowsLayer.id).toBe("flows")
    const rows = flowsLayer.props.data as { i: number; polygon: [number, number][] }[]
    // only two nonzero flow entries produce triangles (L_AB=10, T_BC=-20), K_DA_dc's flow is 0
    expect(rows).toHaveLength(2)
  })

  it("keeps the edges layer a LineLayer when pathGeometry is false", () => {
    const [edges] = buildLayers({ ...baseInputs, pathGeometry: false })
    expect(edges).toBeInstanceOf(LineLayer)
  })

  it("draws edges as a PathLayer along geo.edges.geometry, straight fallback per null entry, when pathGeometry is true", () => {
    const geoWithGeometry: MapGeoResponse = {
      ...geo,
      edges: {
        ...geo.edges,
        geometry: [
          [
            [0, 0],
            [5, 3],
            [10, 0],
          ],
          null,
          null,
          null,
        ],
      },
    }
    const [edges] = buildLayers({ ...baseInputs, geo: geoWithGeometry, pathGeometry: true })
    expect(edges).toBeInstanceOf(PathLayer)
    const rows = edges.props.data as { i: number }[]
    const getPath = props(edges).getPath as (d: { i: number }) => number[][]
    const withGeometry = rows.find((r) => geoWithGeometry.edges.name[r.i] === "L_AB")!
    expect(getPath(withGeometry)).toEqual([
      [0, 0],
      [5, 3],
      [10, 0],
    ])
    const withoutGeometry = rows.find((r) => geoWithGeometry.edges.name[r.i] === "T_BC")!
    // straight fallback, the edge's own two endpoints
    expect(getPath(withoutGeometry)).toEqual([
      [geoWithGeometry.edges.x0[withoutGeometry.i], geoWithGeometry.edges.y0[withoutGeometry.i]],
      [geoWithGeometry.edges.x1[withoutGeometry.i], geoWithGeometry.edges.y1[withoutGeometry.i]],
    ])
  })

  it("colors edges and flow arrows from edgeColorRgb, NULL_RGB for a null entry, instead of branchColor", () => {
    const edgeColorRgb: ([number, number, number] | null)[] = [[10, 20, 30], null, [40, 50, 60], [70, 80, 90]]
    const flowValues = [5, 5, 5, 5]
    const [edges, flowsLayer] = buildLayers({ ...baseInputs, edgeColorRgb, flowValues }) as [Layer, Layer]
    const rows = edges.props.data as { i: number }[]
    const getEdgeColor = props(edges).getColor as (d: { i: number }) => number[]
    const flowRows = flowsLayer.props.data as { i: number }[]
    const getFlowColor = props(flowsLayer).getFillColor as (d: { i: number }) => number[]

    const lAB = rows.find((r) => geo.edges.name[r.i] === "L_AB")!
    const tBC = rows.find((r) => geo.edges.name[r.i] === "T_BC")!
    expect(getEdgeColor(lAB).slice(0, 3)).toEqual([10, 20, 30])
    expect(getEdgeColor(tBC).slice(0, 3)).toEqual(NULL_RGB)

    const flowLAB = flowRows.find((r) => geo.edges.name[r.i] === "L_AB")!
    expect(getFlowColor(flowLAB).slice(0, 3)).toEqual([10, 20, 30])
  })

  it("reverts edges to branchColor when edgeColorRgb is null", () => {
    const [edges] = buildLayers({ ...baseInputs, edgeColorRgb: null })
    const rows = edges.props.data as { i: number }[]
    const getColor = props(edges).getColor as (d: { i: number }) => number[]
    const lAB = rows.find((r) => geo.edges.name[r.i] === "L_AB")! // Line -> rosybrown
    expect(getColor(lAB).slice(0, 3)).toEqual([188, 143, 143])
  })

  it("fills mono wedges and zero-total dots from busColorRgb, NULL_RGB for a null entry, instead of the theme foreground", () => {
    const withColor = glyph({ index: 0, total: 10, wedges: [{ carrier: "wind", value: 10 }] })
    const withoutColor = glyph({ index: 1, total: 10, wedges: [{ carrier: "solar", value: 10 }] })
    const dotGlyph = glyph({ index: 2, total: 0, wedges: [] })
    const busColorRgb: ([number, number, number] | null)[] = [[10, 20, 30], null, [40, 50, 60]]
    const [, pies, dots] = buildLayers({
      ...baseInputs,
      glyphs: [withColor, withoutColor, dotGlyph],
      maxTotal: 10,
      mono: true,
      busColorRgb,
    })
    const pieRows = pies.props.data as { i: number; carrier: string }[]
    const getPieColor = props(pies).getFillColor as (d: { i: number; carrier: string }) => number[]
    expect(getPieColor(pieRows.find((r) => r.carrier === "wind")!).slice(0, 3)).toEqual([10, 20, 30])
    expect(getPieColor(pieRows.find((r) => r.carrier === "solar")!).slice(0, 3)).toEqual(NULL_RGB)

    const dotRows = dots.props.data as { i: number }[]
    const getDotColor = props(dots).getFillColor as (d: { i: number }) => number[]
    expect(getDotColor(dotRows[0]!).slice(0, 3)).toEqual([40, 50, 60])
  })

  it("leaves carrier-colored (grouped) wedges untouched by busColorRgb", () => {
    const busColorRgb: ([number, number, number] | null)[] = [[10, 20, 30]]
    const windGlyph = glyph({ index: 0, total: 10, wedges: [{ carrier: "wind", value: 10 }] })
    const [, pies] = buildLayers({ ...baseInputs, glyphs: [windGlyph], maxTotal: 10, mono: false, busColorRgb })
    const rows = pies.props.data as { i: number; carrier: string }[]
    const getFillColor = props(pies).getFillColor as (d: { i: number; carrier: string }) => number[]
    expect(getFillColor(rows.find((r) => r.carrier === "wind")!).slice(0, 3)).toEqual([0x11, 0x22, 0x33])
  })

  it("draws dots at radius 5 while busColorRgb is active and 2 otherwise", () => {
    const dotGlyph = glyph({ index: 0, total: 0, wedges: [] })
    const [, , coloredDots] = buildLayers({ ...baseInputs, glyphs: [dotGlyph], busColorRgb: [[10, 20, 30]] })
    expect(props(coloredDots).getRadius).toBe(5)

    const [, , plainDots] = buildLayers({ ...baseInputs, glyphs: [dotGlyph], busColorRgb: null })
    expect(props(plainDots).getRadius).toBe(2)
  })
})
