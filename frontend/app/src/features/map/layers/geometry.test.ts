import { describe, expect, expectTypeOf, it } from "vitest"
import type { z } from "zod"
import { radiusFor } from "@/components/map"
import { isMapPayload, type MapPayload } from "@/features/charts"
import { valueScale } from "@/features/charts/compilers/maps"
import { INK } from "@/features/charts/compilers/theme"
import type { PayloadOf } from "@/features/charts/compilers/types"
import { compileOptions, fixture } from "@/features/charts/compilers/test-fixtures"
import { POINT_MIN_RADIUS_PX, lineWidths } from "@/features/charts/geo-style"
import { parseColor } from "@/lib/registry/colour"
import type { ChartDefinition, Schemas } from "@/lib/api/types"
import { definitionOf, instanceOfDefinition } from "./chart-query"
import { geometryQuery, geometryType } from "./geometry"

function payloadOf(name: string): MapPayload {
  const payload = fixture(name)
  if (!isMapPayload(payload)) throw new Error(`${name} is not a map payload`)
  return payload
}

const paletteFor = (payload: MapPayload) => compileOptions(payload, false).palette
const ctx = { isDark: false, time: null, selection: new Set<string>() }

type GeometryData = PayloadOf<"geometry">["data"]

function build(payload: PayloadOf<"geometry">) {
  return geometryType.build(
    payload,
    geometryType.params.parse({ query: payload.definition.query }),
    ctx,
  )
}

function geometry(name: string, edit?: (d: GeometryData) => GeometryData) {
  const base = payloadOf(name) as PayloadOf<"geometry">
  const payload = edit ? { ...base, data: edit(base.data) } : base
  return { payload, layer: build(payload) }
}

describe("geometry layer", () => {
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
    expect(layer.legend!.scale?.kind).toBe("ramp")
    const bare = geometry("geometry.choropleth", (d) => ({ ...d, value: null }))
    expect(bare.layer.legend!.scale).toBeNull()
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
    const scale = layer.legend!.scale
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

describe("geometry layer type", () => {
  it("mirrors the backend query type both ways", () => {
    expectTypeOf<z.output<typeof geometryQuery>>().toExtend<Schemas["GeometryQuery"]>()
    expectTypeOf<Schemas["GeometryQuery"]>().toExtend<z.output<typeof geometryQuery>>()
  })

  it("defaults to a choropleth with an empty query", () => {
    expect(geometryType.params.parse({})).toEqual({ form: "choropleth", query: {} })
  })

  it("accepts each form and refuses an unknown form or key", () => {
    for (const form of ["choropleth", "points", "lines"])
      expect(geometryType.params.safeParse({ form }).success).toBe(true)
    expect(geometryType.params.safeParse({ form: "cells" }).success).toBe(false)
    expect(geometryType.params.safeParse({ query: { nope: 1 } }).success).toBe(false)
  })

  it("maps its file source to files and round-trips a definition", () => {
    const { definition } = payloadOf("geometry.points") as PayloadOf<"geometry">
    const instance = instanceOfDefinition("a", definition)
    expect(instance.source).toEqual({
      kind: "file",
      path: "files" in definition ? definition.files[0] : undefined,
    })
    expect(definitionOf(instance)).toEqual(definition)
  })

  it("round-trips a joined geometry definition with the join file as files[1]", () => {
    const definition = {
      source: "geometry",
      form: "choropleth",
      files: ["geo/regions.geojson", "tables/values.csv"],
      query: { join: { file: "tables/values.csv", on: "id", value: "v", aggregate: "sum" } },
    } as unknown as ChartDefinition
    expect(definitionOf(instanceOfDefinition("a", definition))).toEqual(definition)
  })

  it("refuses a payload of another kind", () => {
    const other = payloadOf("grid.cells") as unknown as PayloadOf<"geometry">
    expect(() => geometryType.build(other, geometryType.params.parse({}), ctx)).toThrow(
      /geometry layer got a grid payload/,
    )
  })
})
