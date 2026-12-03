import { describe, expect, it } from "vitest"
import { radiusFor } from "@/components/map"
import { isMapPayload, type MapPayload } from "@/features/charts"
import { INK } from "@/features/charts/compilers/theme"
import { valueScale } from "@/features/charts/compilers/maps"
import type { PayloadOf } from "@/features/charts/compilers/types"
import {
  PIE_MAX_RADIUS_PX,
  POINT_MIN_RADIUS_PX,
  formatLonLat,
  lineWidths,
  pieBbox,
} from "@/features/charts/geo-style"
import { parseColor } from "@/lib/registry/colour"
import { compileOptions, fixture } from "@/features/charts/compilers/test-fixtures"
import { inputLayer, withOpacity } from "./scene"

function payloadOf(name: string): MapPayload {
  const payload = fixture(name)
  if (!isMapPayload(payload)) throw new Error(`${name} is not a map payload`)
  return payload
}

const paletteFor = (payload: MapPayload) => compileOptions(payload, false).palette

function grid(edit?: (p: PayloadOf<"grid">) => PayloadOf<"grid">) {
  const base = payloadOf("grid.cells") as PayloadOf<"grid">
  const payload = edit ? edit(base) : base
  return { payload, layer: inputLayer(payload, paletteFor(payload)) }
}

type GeometryData = PayloadOf<"geometry">["data"]

function geometry(name: string, edit?: (d: GeometryData) => GeometryData) {
  const base = payloadOf(name) as PayloadOf<"geometry">
  const payload = edit ? { ...base, data: edit(base.data) } : base
  return { payload, layer: inputLayer(payload, paletteFor(payload)) }
}

const pixel = (raster: { pixels: Uint8ClampedArray; width: number }, column: number, row: number) =>
  Array.from(
    raster.pixels.slice((row * raster.width + column) * 4, (row * raster.width + column) * 4 + 4),
  )

describe("inputLayer grid", () => {
  it("bounds are the cell edges and row 0 is the northmost row", () => {
    const { payload, layer } = grid()
    expect(layer.bounds).toEqual({ west: 6, east: 12, south: 47, north: 53 })
    const [raster] = layer.scene.rasters
    expect(raster).toMatchObject({
      id: "grid",
      width: 6,
      height: 6,
      bounds: layer.bounds,
      alpha: 0.8,
    })
    const scale = valueScale({
      values: payload.data.values.flat().filter((v): v is number => v !== null),
      unit: payload.unit,
      theme: paletteFor(payload).theme,
      dimension: 2,
    })
    const topLeft = payload.data.values[5]![0]!
    expect(pixel(raster!, 0, 0)).toEqual([...parseColor(scale.colorOf(topLeft)!)!, 255])
    expect(layer.hover({ kind: "cell", id: "grid", column: 0, row: 0 })).toMatchObject({
      where: "6.50°E, 52.50°N",
    })
  })

  it("makes masked cells transparent", () => {
    const { layer } = grid((p) => ({
      ...p,
      data: {
        ...p.data,
        values: p.data.values.map((r, j) => (j === 5 ? r.map((v, i) => (i === 0 ? null : v)) : r)),
      },
    }))
    expect(pixel(layer.scene.rasters[0]!, 0, 0)).toEqual([0, 0, 0, 0])
    expect(layer.hover({ kind: "cell", id: "grid", column: 0, row: 0 })).toBeNull()
  })

  it("puts north up for descending y too", () => {
    const { layer } = grid()
    const flipped = grid((p) => ({
      ...p,
      data: { ...p.data, y: [...p.data.y].reverse(), values: [...p.data.values].reverse() },
    }))
    expect(flipped.layer.scene.rasters[0]!.pixels).toEqual(layer.scene.rasters[0]!.pixels)
  })

  it("hints the cell size and coarsening", () => {
    expect(grid().layer.legend.hint).toBe("1° cells")
    const coarse = grid((p) => ({ ...p, data: { ...p.data, factor: 4 } }))
    expect(coarse.layer.legend.hint).toBe("1° cells, coarsened 4×")
  })

  it("hovers a cell with its place and value", () => {
    const { payload, layer } = grid()
    const hover = layer.hover({ kind: "cell", id: "grid", column: 2, row: 1 })
    expect(hover).toMatchObject({ kind: "cell", name: payload.data.name, where: "8.50°E, 51.50°N" })
    expect(hover && hover.kind === "cell" && hover.value).toEqual({
      number: expect.any(String),
      unit: expect.any(String),
    })
    expect(layer.hover({ kind: "shape", id: "0" })).toBeNull()
  })
})

describe("inputLayer classed grid", () => {
  const classed = () => {
    const base = payloadOf("grid.cells.classes") as PayloadOf<"grid">
    return { payload: base, layer: inputLayer(base, paletteFor(base)) }
  }

  it("paints each class colour, the palette for a missing one, and nothing for null", () => {
    const { payload, layer } = classed()
    const theme = paletteFor(payload).theme
    const raster = layer.scene.rasters[0]!
    // The fixture's y runs south to north, so its first row is the bottom pixel row,
    // which holds only the lone Forest cell; the row above it is the first full one.
    const bottom = raster.height - 2
    expect(pixel(raster, 0, bottom)).toEqual([0, 0, 0, 0])
    expect(pixel(raster, 1, bottom)).toEqual([...parseColor(theme.categorical[1]!)!, 255])
    expect(pixel(raster, 0, 0)).toEqual([...parseColor("#d62728")!, 255])
    expect(pixel(raster, 13, bottom)).toEqual([...parseColor("#2ca02c")!, 255])
  })

  it("shows a category legend of the classes", () => {
    const { payload, layer } = classed()
    const theme = paletteFor(payload).theme
    expect(layer.legend.scale).toEqual({
      kind: "categories",
      items: [
        { color: "#d62728", label: "Urban" },
        { color: theme.categorical[1], label: "Cropland" },
        { color: "#2ca02c", label: "Forest" },
      ],
    })
  })

  it("names the class on hover instead of a number", () => {
    const { layer } = classed()
    const bottom = layer.scene.rasters[0]!.height - 2
    expect(layer.hover({ kind: "cell", id: "grid", column: 13, row: bottom })).toMatchObject({
      kind: "cell",
      value: null,
      category: { label: "Forest", color: "#2ca02c" },
    })
    expect(layer.hover({ kind: "cell", id: "grid", column: 0, row: bottom })).toBeNull()
  })
})

describe("inputLayer geometry", () => {
  it("colours a choropleth by the scale under a land border, outline-only without a value", () => {
    const { payload, layer } = geometry("geometry.choropleth")
    const theme = paletteFor(payload).theme
    const values = payload.data.features.map((f) => (f.properties as { mw: number }).mw)
    const scale = valueScale({ values, unit: payload.unit, theme })
    layer.scene.shapes.forEach((shape, i) => {
      expect(shape.fill).toEqual(parseColor(scale.colorOf(values[i]!)!))
      expect(shape.stroke).toEqual(parseColor(theme.landBorder))
      expect(shape.widthPx).toBe(0.5)
    })
    expect(layer.defaultOpacity).toBe(0.75)
    expect(layer.legend.scale?.kind).toBe("ramp")
    const bare = geometry("geometry.choropleth", (d) => ({ ...d, value: null }))
    expect(bare.layer.legend.scale).toBeNull()
    expect(bare.layer.scene.shapes[0]).toMatchObject({
      fill: null,
      stroke: parseColor(theme.ink),
      widthPx: INK.mark,
    })
  })

  it("sizes points area-true with a white stroke and category swatches", () => {
    const { payload, layer } = geometry("geometry.points")
    const palette = paletteFor(payload)
    const mw = payload.data.features.map((f) => (f.properties as { mw: number }).mw)
    const largest = Math.max(...mw)
    layer.scene.shapes.forEach((shape, i) => {
      expect(shape.radiusPx).toBe(Math.max(POINT_MIN_RADIUS_PX, radiusFor(mw[i]!, largest, 16)))
      expect(shape.stroke).toEqual([255, 255, 255])
      expect(shape.widthPx).toBe(1)
    })
    const kind = (payload.data.features[0]!.properties as { kind: string }).kind
    expect(layer.scene.shapes[0]!.fill).toEqual(parseColor(palette.colorFor(kind, "kind")))
    const scale = layer.legend.scale
    expect(scale?.kind).toBe("categories")
    expect(scale && scale.kind === "categories" && scale.items[0]).toEqual({
      color: palette.colorFor(kind, "kind"),
      label: palette.nameFor(kind, "kind"),
    })
    expect(layer.defaultOpacity).toBe(1)
    expect(layer.bounds).toEqual({ west: 7, south: 48.2, east: 11.2, north: 52.2 })
  })

  it("widths lines by value", () => {
    const { payload, layer } = geometry("geometry.lines")
    const caps = payload.data.features.map((f) => (f.properties as { capacity: number }).capacity)
    const width = lineWidths(caps)
    layer.scene.shapes.forEach((shape, i) => {
      expect(shape.widthPx).toBe(width(caps[i]!))
      expect(shape.fill).toBeNull()
    })
    expect(layer.legend).toMatchObject({ scale: null, hint: "width by value" })
  })

  it("hovers a feature by name, category and value", () => {
    const { payload, layer } = geometry("geometry.points")
    const palette = paletteFor(payload)
    const hover = layer.hover({ kind: "shape", id: "0" })
    expect(hover).toMatchObject({
      kind: "feature",
      name: "Alder",
      category: { color: palette.colorFor("wind", "kind"), label: palette.nameFor("wind", "kind") },
    })
    expect(hover && hover.kind === "feature" && hover.value).toMatchObject({
      number: expect.stringContaining("120"),
    })
    const bare = geometry("geometry.points", (d) => ({ ...d, value: null, category: null }))
    expect(bare.layer.hover({ kind: "shape", id: "0" })).toMatchObject({
      category: null,
      value: null,
    })
  })
})

describe("withOpacity", () => {
  it("sets alpha on rasters and shapes and keeps the pixel buffer", () => {
    const { layer } = grid()
    const next = withOpacity(layer.scene, 0.3)
    expect(next.rasters[0]!.alpha).toBe(0.3)
    expect(next.rasters[0]!.pixels).toBe(layer.scene.rasters[0]!.pixels)
    const shapes = geometry("geometry.lines").layer.scene
    expect(withOpacity(shapes, 0.5).shapes.every((s) => s.alpha === 0.5)).toBe(true)
  })
})

describe("Scale.colorOf", () => {
  const theme = paletteFor(payloadOf("grid.cells")).theme
  it("matches the continuous ends and clamps", () => {
    const scale = valueScale({ values: [0, 10], unit: null, theme })
    expect(scale.colorOf(-5)).toBe(scale.colorOf(0))
    expect(scale.colorOf(99)).toBe(scale.colorOf(10))
    expect(scale.colorOf(0)).not.toBe(scale.colorOf(10))
    expect(scale.legend).toMatchObject({ kind: "ramp", low: 0, high: 10 })
    expect(valueScale({ values: [3], unit: null, theme }).colorOf(3)).toMatch(/^#/)
  })
  it("gives no colour outside a set range", () => {
    const scale = valueScale({ values: [0, 10], unit: null, theme, range: [2, 8] })
    expect(scale.colorOf(1)).toBeNull()
    expect(scale.colorOf(9)).toBeNull()
    expect(scale.colorOf(2)).toMatch(/^#/)
    expect(scale.colorOf(8)).toMatch(/^#/)
  })
  it("picks the band holding the value", () => {
    const scale = valueScale({ values: [0, 10], unit: null, theme, bands: [0, 5, 10] })
    if (scale.legend.kind !== "bands") throw new Error("expected bands")
    const [below, first, second, above] = scale.legend.pieces.map((p) => p.color)
    expect(scale.colorOf(-1)).toBe(below)
    expect(scale.colorOf(2)).toBe(first)
    expect(scale.colorOf(5)).toBe(first)
    expect(scale.colorOf(5.1)).toBe(second)
    expect(scale.colorOf(11)).toBe(above)
  })
})

describe("inputLayer capacity map", () => {
  const payload = payloadOf("capacity_map.capacity_map") as PayloadOf<"geo">
  const palette = paletteFor(payload)
  const layer = inputLayer(payload, palette)
  const totals = payload.data.pies.map((p) => p.slices.reduce((s, x) => s + x.value, 0))

  it("emits one point per pie with carrier-coloured wedges and nothing else", () => {
    const { points, rasters, shapes } = layer.scene
    expect(points).toHaveLength(payload.data.pies.length)
    expect(rasters).toEqual([])
    expect(shapes).toEqual([])
    points.forEach((point, i) => {
      const pie = payload.data.pies[i]!
      expect(point).toMatchObject({
        id: pie.bus,
        position: [pie.lon, pie.lat],
        alpha: 1,
        ring: false,
        fill: parseColor(palette.theme.surface),
      })
      expect(point.wedges).toEqual(
        pie.slices.map((s) => ({
          value: s.value,
          color: parseColor(palette.colorFor(s.carrier, "carrier")),
        })),
      )
    })
    expect(Math.max(...points.map((p) => p.radiusPx))).toBe(PIE_MAX_RADIUS_PX)
    expect(points[totals.indexOf(Math.max(...totals))]!.radiusPx).toBe(PIE_MAX_RADIUS_PX)
  })

  it("frames the buses and lists each carrier once", () => {
    const [west, south, east, north] = pieBbox(payload.data.pies)
    expect(layer.bounds).toEqual({ west, south, east, north })
    expect(layer.defaultOpacity).toBe(1)
    const carriers = [...new Set(payload.data.pies.flatMap((p) => p.slices.map((s) => s.carrier)))]
    expect(layer.legend.unit).toBe(payload.unit === null ? undefined : payload.unit)
    expect(layer.legend.scale).toEqual({
      kind: "categories",
      items: carriers.map((c) => ({
        color: palette.colorFor(c, "carrier"),
        label: palette.nameFor(c, "carrier"),
      })),
    })
  })

  it("lists every slice on hover and gives null for an unknown id", () => {
    const pie = payload.data.pies[0]!
    const hover = layer.hover({ kind: "point", id: pie.bus })
    if (hover?.kind !== "pie") throw new Error("expected a pie hover")
    expect(hover.name).toBe(pie.bus)
    expect(hover.where).toBe(formatLonLat(pie.lon, pie.lat))
    expect(hover.slices).toHaveLength(pie.slices.length)
    expect(hover.slices.map((s) => s.item.label)).toEqual(
      pie.slices.map((s) => palette.nameFor(s.carrier, "carrier")),
    )
    expect(layer.hover({ kind: "point", id: "no-such-bus" })).toBeNull()
  })

  it("applies opacity to points", () => {
    expect(withOpacity(layer.scene, 0.3).points.every((p) => p.alpha === 0.3)).toBe(true)
  })
})
