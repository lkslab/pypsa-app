import { describe, expect, expectTypeOf, it } from "vitest"
import type { z } from "zod"
import { isMapPayload, type MapPayload } from "@/features/charts"
import { valueScale } from "@/features/charts/compilers/maps"
import type { PayloadOf } from "@/features/charts/compilers/types"
import { compileOptions, fixture } from "@/features/charts/compilers/test-fixtures"
import { parseColor } from "@/lib/registry/colour"
import type { Schemas } from "@/lib/api/types"
import { definitionOf, instanceOfDefinition } from "./chart-query"
import { gridType, gridQuery } from "./grid"

function payloadOf(name: string): MapPayload {
  const payload = fixture(name)
  if (!isMapPayload(payload)) throw new Error(`${name} is not a map payload`)
  return payload
}

const paletteFor = (payload: MapPayload) => compileOptions(payload, false).palette
const ctx = { isDark: false, time: null, selection: new Set<string>() }

function grid(edit?: (p: PayloadOf<"grid">) => PayloadOf<"grid">) {
  const base = payloadOf("grid.cells") as PayloadOf<"grid">
  const payload = edit ? edit(base) : base
  return { payload, layer: build(payload) }
}

function build(payload: PayloadOf<"grid">) {
  return gridType.build(payload, gridType.params.parse({ query: payload.definition.query }), ctx)
}

const pixel = (raster: { pixels: Uint8ClampedArray; width: number }, column: number, row: number) =>
  Array.from(
    raster.pixels.slice((row * raster.width + column) * 4, (row * raster.width + column) * 4 + 4),
  )

describe("grid layer", () => {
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
    expect(grid().layer.legend!.hint).toBe("1° cells")
    const coarse = grid((p) => ({ ...p, data: { ...p.data, factor: 4 } }))
    expect(coarse.layer.legend!.hint).toBe("1° cells, coarsened 4×")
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

describe("classed grid layer", () => {
  const classed = () => {
    const base = payloadOf("grid.cells.classes") as PayloadOf<"grid">
    return { payload: base, layer: build(base) }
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
    expect(layer.legend!.scale).toEqual({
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
    if (scale.legend!.kind !== "bands") throw new Error("expected bands")
    const [below, first, second, above] = scale.legend!.pieces.map((p) => p.color)
    expect(scale.colorOf(-1)).toBe(below)
    expect(scale.colorOf(2)).toBe(first)
    expect(scale.colorOf(5)).toBe(first)
    expect(scale.colorOf(5.1)).toBe(second)
    expect(scale.colorOf(11)).toBe(above)
  })
})

describe("grid layer type", () => {
  it("mirrors the backend query type both ways", () => {
    expectTypeOf<z.output<typeof gridQuery>>().toExtend<Schemas["GridQuery"]>()
    expectTypeOf<Schemas["GridQuery"]>().toExtend<z.output<typeof gridQuery>>()
  })

  it("defaults to cells with an empty query", () => {
    expect(gridType.params.parse({})).toEqual({ form: "cells", query: {} })
  })

  it("accepts a valid value and refuses an unknown key or a wrong form", () => {
    expect(gridType.params.safeParse({ query: { variable: "t", bands: [1, 2] } }).success).toBe(
      true,
    )
    expect(gridType.params.safeParse({ query: { nope: 1 } }).success).toBe(false)
    expect(gridType.params.safeParse({ form: "choropleth" }).success).toBe(false)
  })

  it("maps its file source to files and round-trips a definition", () => {
    const { definition } = payloadOf("grid.cells") as PayloadOf<"grid">
    const instance = instanceOfDefinition("a", definition)
    expect(instance.source).toEqual({
      kind: "file",
      path: "files" in definition ? definition.files[0] : undefined,
    })
    expect(definitionOf(instance)).toEqual(definition)
  })

  it("refuses a payload of another kind", () => {
    const other = payloadOf("geometry.choropleth") as unknown as PayloadOf<"grid">
    expect(() => gridType.build(other, gridType.params.parse({}), ctx)).toThrow(
      /grid layer got a geometry payload/,
    )
  })
})
