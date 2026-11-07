import { describe, expect, it } from "vitest"
import {
  colorScale,
  MAX_RADIUS_PX,
  MAX_WIDTH_PX,
  themeForeground,
  type Bounds,
} from "@/components/map"
import type { MapGeoResponse } from "@/lib/api/types"
import type { BusGlyph, MapGlyphs } from "../glyphs/glyphs"
import { branchKeys, buildScene, type LayerEncoding, type SceneInput } from "./scene"

/** Three locations, A and B inside `VIEW` and C outside, with a bent Line from A to B and a carrier Link from B to C. */
const geo: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["A", "B", "C"],
    bus: ["A", "B", "C"],
    x: [0, 10, 100],
    y: [0, 0, 50],
    country: [null, null, null],
    v_nom: [null, null, null],
  },
  edges: {
    name: ["L_AB", "K_BC"],
    component: ["Line", "Link"],
    carrier: [null, "H2"],
    loc0: ["A", "B"],
    loc1: ["B", "C"],
    x0: [0, 10],
    y0: [0, 0],
    x1: [10, 100],
    y1: [0, 50],
    length: [10, 100],
    geometry: [
      [
        [0, 0],
        [5, 1],
        [10, 0],
      ],
      null,
    ],
  },
}

const VIEW: Bounds = { west: -1, south: -1, east: 11, north: 1 }

const OFF = { state: "off" } as const
const encoding: LayerEncoding = {
  resolutions: { size: OFF, buscolor: OFF, width: OFF, branchcolor: OFF, flow: OFF },
  scale: 1,
  grouped: true,
  splitActive: false,
  mono: false,
  busColormap: "viridis",
  branchColormap: "viridis",
}

const colorFor = (c: string): string =>
  ({ wind: "#112233", solar: "#445566", H2: "no-such-colour" })[c] ?? "gray"

function bus(id: string, index: number, total: number, carrier = "wind"): BusGlyph {
  const [x, y] = [geo.locations.x[index]!, geo.locations.y[index]!]
  return {
    id,
    index,
    location: id,
    bus: id,
    position: [x, y],
    total,
    wedges: total > 0 ? [{ carrier, value: total }] : [],
    negTotal: 0,
    negWedges: [],
  }
}

function glyphsOf(overrides: Partial<MapGlyphs> = {}): MapGlyphs {
  return {
    buses: [bus("A", 0, 100), bus("B", 1, 0), bus("C", 2, 400)],
    branchValues: null,
    flowValues: null,
    busColorValues: null,
    branchColorValues: null,
    carriers: ["wind"],
    ...overrides,
  }
}

function inputOf(overrides: Partial<SceneInput> = {}): SceneInput {
  return {
    geo,
    glyphs: glyphsOf(),
    encoding,
    selection: new Set(),
    selectedBranch: null,
    hidden: new Set(),
    viewBounds: VIEW,
    colorFor,
    geometry: false,
    theme: "light",
    ...overrides,
  }
}

describe("buildScene points", () => {
  it("emits one point per location, keyed on the location name at its position", () => {
    const { points } = buildScene(inputOf())
    expect(points.map((p) => [p.id, p.position])).toEqual([
      ["A", [0, 0]],
      ["B", [10, 0]],
      ["C", [100, 50]],
    ])
  })

  it("rings the selected point and dims the others; nothing dims without a selection", () => {
    const { points } = buildScene(inputOf({ selection: new Set(["A"]) }))
    const [a, b, c] = points
    expect(a!.ring).toBe(true)
    expect(a!.alpha).toBe(1)
    expect(b!.ring).toBe(false)
    expect(b!.alpha).toBeGreaterThan(0)
    expect(b!.alpha).toBeLessThan(1)
    expect(c!.alpha).toBe(b!.alpha)

    const plain = buildScene(inputOf())
    expect(plain.points.every((p) => p.alpha === 1 && !p.ring)).toBe(true)
  })

  it("sizes the largest glyph in view at the full radius, a larger one outside the view beyond it", () => {
    // A is the largest total in VIEW so it takes MAX_RADIUS_PX, and C is area-true against it.
    const { points } = buildScene(inputOf())
    expect(points[0]!.radiusPx).toBeCloseTo(MAX_RADIUS_PX)
    expect(points[2]!.radiusPx).toBeCloseTo(2 * MAX_RADIUS_PX)
  })

  it("falls back to every glyph when none is in view, and honours the scale", () => {
    const { points } = buildScene(
      inputOf({ viewBounds: null, encoding: { ...encoding, scale: 0.5 } }),
    )
    expect(points[2]!.radiusPx).toBeCloseTo(MAX_RADIUS_PX / 2)
    expect(points[0]!.radiusPx).toBeCloseTo(MAX_RADIUS_PX / 4)
  })

  it("draws a bus without totals as a dot: no wedges, no lower half, a fixed small radius", () => {
    const { points } = buildScene(inputOf())
    const dot = points[1]!
    expect(dot.wedges).toEqual([])
    expect(dot.lower).toBeUndefined()
    expect(dot.radiusPx).toBeGreaterThan(0)
    expect(dot.radiusPx).toBeLessThan(points[0]!.radiusPx)
  })

  it("colours a wedge through colorFor and falls back to grey for an unparsable colour", () => {
    const glyphs = glyphsOf({ buses: [bus("A", 0, 100, "wind"), bus("B", 1, 50, "H2")] })
    const { points } = buildScene(inputOf({ glyphs }))
    expect(points[0]!.wedges).toEqual([{ value: 100, color: [0x11, 0x22, 0x33] }])
    expect(points[1]!.wedges).toEqual([{ value: 50, color: [128, 128, 128] }])
  })

  it("fills a mono glyph's wedge with the point fill, not the carrier colour", () => {
    const { points } = buildScene(inputOf({ encoding: { ...encoding, mono: true } }))
    const a = points[0]!
    expect(a.wedges[0]!.color).toEqual(a.fill)
    expect(a.wedges[0]!.color).not.toEqual([0x11, 0x22, 0x33])
  })

  it("fills a dot and a mono glyph in the engine's theme foreground", () => {
    const mono = { ...encoding, mono: true }
    const light = buildScene(inputOf({ encoding: mono, theme: "light" })).points
    const dark = buildScene(inputOf({ encoding: mono, theme: "dark" })).points
    expect(light[1]!.fill).toEqual(themeForeground("light"))
    expect(light[0]!.wedges[0]!.color).toEqual(themeForeground("light"))
    expect(dark[1]!.fill).toEqual(themeForeground("dark"))
    expect(dark[1]!.fill).not.toEqual(light[1]!.fill)
  })

  it("adds the lower half under split, sized by negTotal against the same ladder", () => {
    const a: BusGlyph = {
      ...bus("A", 0, 100),
      negTotal: 25,
      negWedges: [{ carrier: "solar", value: 25 }],
    }
    const { points } = buildScene(
      inputOf({
        glyphs: glyphsOf({ buses: [a, bus("B", 1, 0)] }),
        encoding: { ...encoding, splitActive: true },
      }),
    )
    expect(points[0]!.radiusPx).toBeCloseTo(MAX_RADIUS_PX)
    expect(points[0]!.lower).toEqual({
      radiusPx: MAX_RADIUS_PX / 2,
      wedges: [{ value: 25, color: [0x44, 0x55, 0x66] }],
    })
    // A split glyph with nothing negative still carries an (empty) lower half, so it draws as a semicircle.
    const { points: plain } = buildScene(inputOf({ encoding: { ...encoding, splitActive: true } }))
    expect(plain[0]!.lower).toEqual({ radiusPx: 0, wedges: [] })
    expect(plain[1]!.lower).toBeUndefined()
  })

  it("fills by value through the bus colormap, grey for a bus without a value", () => {
    const values = [10, null, 30]
    const scale = colorScale(values, "plasma")!
    const { points } = buildScene(
      inputOf({
        glyphs: glyphsOf({ busColorValues: values }),
        encoding: { ...encoding, busColormap: "plasma" },
      }),
    )
    expect(points[0]!.fill).toEqual(scale.rgb(10))
    expect(points[2]!.fill).toEqual(scale.rgb(30))
    expect(points[1]!.fill).toEqual([128, 128, 128])
  })
})

describe("buildScene lines", () => {
  it("emits one line per edge, keyed `component:name` on the layer `component:carrier`, and passes hidden through", () => {
    const hidden = new Set(["Link:H2"])
    const scene = buildScene(inputOf({ hidden }))
    expect(scene.lines.map((l) => [l.id, l.layer])).toEqual([
      ["Line:L_AB", "Line:"],
      ["Link:K_BC", "Link:H2"],
    ])
    expect(scene.hidden).toBe(hidden)
  })

  it("draws every edge at the floor width without a width channel, and sqrt-scales |value| with one", () => {
    expect(buildScene(inputOf()).lines.map((l) => l.widthPx)).toEqual([1, 1])
    const { lines } = buildScene(inputOf({ glyphs: glyphsOf({ branchValues: [-4, 1] }) }))
    expect(lines[0]!.widthPx).toBeCloseTo(MAX_WIDTH_PX)
    expect(lines[1]!.widthPx).toBeCloseTo(MAX_WIDTH_PX / 2)
  })

  it("takes the path from the geometry when on, else from the two endpoints", () => {
    const straight = buildScene(inputOf({ geometry: false })).lines
    expect(straight[0]!.path).toEqual([
      [0, 0],
      [10, 0],
    ])
    const bent = buildScene(inputOf({ geometry: true })).lines
    expect(bent[0]!.path).toEqual([
      [0, 0],
      [5, 1],
      [10, 0],
    ])
    // An edge without a geometry still falls back to its endpoints.
    expect(bent[1]!.path).toEqual([
      [10, 0],
      [100, 50],
    ])
  })

  it("adds a flow arrow pointing against the path for a negative flow and none for a null or zero flow", () => {
    const { lines } = buildScene(inputOf({ glyphs: glyphsOf({ flowValues: [-5, null] }) }))
    expect(lines[0]!.arrow).toEqual({ headPx: expect.any(Number), direction: -1 })
    expect(lines[0]!.arrow!.headPx).toBeGreaterThan(0)
    expect(lines[1]!.arrow).toBeUndefined()
    const zero = buildScene(inputOf({ glyphs: glyphsOf({ flowValues: [0, 5] }) })).lines
    expect(zero[0]!.arrow).toBeUndefined()
    expect(zero[1]!.arrow?.direction).toBe(1)
  })

  it("colours a Line, a Transformer and a DC or bare Link by component, a carrier Link by its carrier", () => {
    const geoKinds: MapGeoResponse = {
      ...geo,
      edges: {
        ...geo.edges,
        name: ["l", "t", "k_dc", "k_bare", "k_wind", "k_h2"],
        component: ["Line", "Transformer", "Link", "Link", "Link", "Link"],
        carrier: [null, null, "DC", null, "wind", "H2"],
        loc0: ["A", "A", "A", "A", "A", "A"],
        loc1: ["B", "B", "B", "B", "B", "B"],
        x0: [0, 0, 0, 0, 0, 0],
        y0: [0, 0, 0, 0, 0, 0],
        x1: [10, 10, 10, 10, 10, 10],
        y1: [0, 0, 0, 0, 0, 0],
        length: [10, 10, 10, 10, 10, 10],
        geometry: [null, null, null, null, null, null],
      },
    }
    const { lines } = buildScene(inputOf({ geo: geoKinds }))
    const [line, transformer, dc, bare, wind, h2] = lines.map((l) => l.color)
    // CSS rosybrown, orange and darkseagreen.
    expect(line).toEqual([188, 143, 143])
    expect(transformer).toEqual([255, 165, 0])
    expect(dc).toEqual([143, 188, 143])
    expect(bare).toEqual(dc)
    expect(wind).toEqual([0x11, 0x22, 0x33])
    expect(h2).toEqual([128, 128, 128])
  })

  it("colours by value through the branch colormap, grey for an edge without a value", () => {
    const values = [2, null]
    const scale = colorScale(values, "magma")!
    const { lines } = buildScene(
      inputOf({
        glyphs: glyphsOf({ branchColorValues: values }),
        encoding: { ...encoding, branchColormap: "magma" },
      }),
    )
    expect(lines[0]!.color).toEqual(scale.rgb(2))
    expect(lines[1]!.color).toEqual([128, 128, 128])
  })

  it("rings the selected line and keeps it and any edge touching a selected point undimmed", () => {
    const { lines } = buildScene(
      inputOf({ selection: new Set(["A"]), selectedBranch: "Link:K_BC" }),
    )
    const [ab, bc] = lines
    expect(ab!.ring).toBe(false)
    expect(ab!.alpha).toBe(1)
    expect(bc!.ring).toBe(true)
    expect(bc!.alpha).toBe(1)
    const { lines: dimmed } = buildScene(inputOf({ selection: new Set(["A"]) }))
    expect(dimmed[1]!.alpha).toBeLessThan(1)
  })
})

describe("branchKeys", () => {
  it("lists each distinct layer key once, in first-seen order, with its component and carrier", () => {
    expect(branchKeys(geo)).toEqual([
      { key: "Line:", component: "Line", carrier: null },
      { key: "Link:H2", component: "Link", carrier: "H2" },
    ])
  })

  it("matches the layer keys the scene's lines carry", () => {
    const keys = new Set(buildScene(inputOf()).lines.map((l) => l.layer))
    expect(branchKeys(geo).map((k) => k.key)).toEqual([...keys])
  })
})
