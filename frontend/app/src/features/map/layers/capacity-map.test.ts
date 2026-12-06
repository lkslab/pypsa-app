import { describe, expect, expectTypeOf, it } from "vitest"
import type { z } from "zod"
import { isMapPayload, type MapPayload } from "@/features/charts"
import type { PayloadOf } from "@/features/charts/compilers/types"
import { compileOptions, fixture } from "@/features/charts/compilers/test-fixtures"
import { parseColor } from "@/lib/registry/colour"
import { PIE_MAX_RADIUS_PX, formatLonLat, pieBbox } from "@/features/charts/geo-style"
import type { Schemas } from "@/lib/api/types"
import { definitionOf, instanceOfDefinition } from "./chart-query"
import { withOpacity } from "./opacity"
import { capacityMapQuery, capacityMapType } from "./capacity-map"

function payloadOf(name: string): MapPayload {
  const payload = fixture(name)
  if (!isMapPayload(payload)) throw new Error(`${name} is not a map payload`)
  return payload
}

const paletteFor = (payload: MapPayload) => compileOptions(payload, false).palette
const ctx = { isDark: false, time: null, selection: new Set<string>() }

describe("capacity map layer", () => {
  const payload = payloadOf("capacity_map.capacity_map") as PayloadOf<"geo">
  const palette = paletteFor(payload)
  const layer = capacityMapType.build(
    payload,
    capacityMapType.params.parse({ query: payload.definition.query }),
    ctx,
  )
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
    expect(layer.legend!.unit).toBe(payload.unit === null ? undefined : payload.unit)
    expect(layer.legend!.scale).toEqual({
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

describe("capacity map layer type", () => {
  it("mirrors the backend query type both ways", () => {
    expectTypeOf<z.output<typeof capacityMapQuery>>().toExtend<Schemas["CapacityMapQuery"]>()
    expectTypeOf<Schemas["CapacityMapQuery"]>().toExtend<z.output<typeof capacityMapQuery>>()
  })

  it("defaults to the optimal capacity metric", () => {
    expect(capacityMapType.params.parse({})).toEqual({
      form: "capacity_map",
      query: { metric: "optimal_capacity" },
    })
  })

  it("accepts a valid query and refuses a bad metric or key", () => {
    expect(
      capacityMapType.params.safeParse({
        query: { metric: "installed_capacity", carrier: ["wind"] },
      }).success,
    ).toBe(true)
    expect(capacityMapType.params.safeParse({ query: { metric: "peak" } }).success).toBe(false)
    expect(capacityMapType.params.safeParse({ query: { nope: 1 } }).success).toBe(false)
  })

  it("maps its network source to networks and round-trips a definition", () => {
    const { definition } = payloadOf("capacity_map.capacity_map") as PayloadOf<"geo">
    const instance = instanceOfDefinition("a", definition)
    expect(instance.source).toEqual({
      kind: "network",
      path: "networks" in definition ? definition.networks[0] : undefined,
    })
    expect(definitionOf(instance)).toEqual(definition)
  })

  it("refuses a payload of another kind", () => {
    const other = payloadOf("grid.cells") as unknown as PayloadOf<"geo">
    expect(() => capacityMapType.build(other, capacityMapType.params.parse({}), ctx)).toThrow(
      /capacity map layer got a grid payload/,
    )
  })
})
