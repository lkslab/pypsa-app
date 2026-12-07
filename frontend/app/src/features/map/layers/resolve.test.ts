import { describe, expect, it } from "vitest"
import { z } from "zod"
import type { Scene } from "@/components/map"
import type { BuildContext, LayerInstance, LayerState, LayerType } from "./contract"
import { createRegistry } from "./registry-core"
import { resolveLayers, routeHover } from "./resolve"

const empty: Scene = { rasters: [], shapes: [], lines: [], points: [], hidden: new Set() }
const bounds = (west: number) => ({ west, east: west + 1, south: 0, north: 1 })

interface Data {
  west: number
}

function fake(id: string, extra: Partial<LayerType<object, Data>> = {}): LayerType<object, Data> {
  return {
    id,
    label: id,
    source: z.object({ kind: z.literal("file"), path: z.string() }) as never,
    params: z.strictObject({}),
    load: () => ({}) as never,
    build: (data) => ({
      scene: {
        ...empty,
        shapes: [{ id: "s", alpha: 1 }] as never,
        rasters: [{ id: "r", alpha: 1 }] as never,
      },
      bounds: bounds(data.west),
      legend: null,
      defaultOpacity: 0.5,
      hover: (pick) => ({ kind: "feature", name: `${id}:${pick.id}`, category: null, value: null }),
    }),
    ...extra,
  }
}

const registry = createRegistry([fake("a"), fake("b")])
const ctx = { isDark: false, time: null, selection: new Set<string>(), interaction: "pan" as const }
const inst = (id: string, type = "a", extra: Partial<LayerInstance> = {}): LayerInstance => ({
  id,
  type,
  source: { kind: "file", path: "x" } as never,
  params: {},
  visible: true,
  ...extra,
})
const ready = (west: number): LayerState<unknown> => ({ kind: "ready", data: { west } })

describe("resolveLayers", () => {
  it("emits groups in instance order, so reversing the list reverses them", () => {
    const states = { one: ready(0), two: ready(5) }
    const up = resolveLayers(registry, [inst("one"), inst("two", "b")], states, ctx)
    const down = resolveLayers(registry, [inst("two", "b"), inst("one")], states, ctx)
    expect(up.groups.map((g) => g.id)).toEqual(["one", "two"])
    expect(down.groups.map((g) => g.id)).toEqual(["two", "one"])
  })

  it("keeps two instances of one type distinct", () => {
    const { groups } = resolveLayers(
      registry,
      [inst("one"), inst("two")],
      { one: ready(0), two: ready(0) },
      ctx,
    )
    expect(groups.map((g) => g.id)).toEqual(["one", "two"])
  })

  it("leaves a hidden layer out of groups and bounds", () => {
    const {
      groups,
      bounds: b,
      layers,
    } = resolveLayers(
      registry,
      [inst("one"), inst("two", "a", { visible: false })],
      { one: ready(0), two: ready(10) },
      ctx,
    )
    expect(groups.map((g) => g.id)).toEqual(["one"])
    expect(b).toEqual(bounds(0))
    expect(layers).toHaveLength(2)
  })

  it("still builds a hidden ready layer, with its legend and default opacity", () => {
    const { layers } = resolveLayers(
      registry,
      [inst("one", "a", { visible: false })],
      { one: ready(0) },
      ctx,
    )
    expect(layers[0]!.built).not.toBeNull()
    expect(layers[0]!.opacity).toBe(0.5)
  })

  it("covers every visible layer in the bounds", () => {
    const { bounds: b } = resolveLayers(
      registry,
      [inst("one"), inst("two")],
      { one: ready(0), two: ready(10) },
      ctx,
    )
    expect(b).toEqual({ west: 0, east: 11, south: 0, north: 1 })
  })

  it("skips layers that are not ready and has null bounds when none is", () => {
    const r = resolveLayers(registry, [inst("one")], { one: { kind: "pending" } }, ctx)
    expect(r.groups).toEqual([])
    expect(r.bounds).toBeNull()
    expect(r.layers[0]!.built).toBeNull()
  })

  it("uses the default opacity, and an explicit one beats it", () => {
    const { layers, groups } = resolveLayers(
      registry,
      [inst("one"), inst("two", "a", { opacity: 0.2 })],
      { one: ready(0), two: ready(0) },
      ctx,
    )
    expect(layers.map((l) => l.opacity)).toEqual([0.5, 0.2])
    expect(groups[1]!.scene.shapes[0]!.alpha).toBe(0.2)
    expect(groups[1]!.scene.rasters[0]!.alpha).toBe(0.2)
  })

  it("passes ctx.time to build and exposes the time axis", () => {
    const seen: (string | null)[] = []
    const timed = createRegistry([
      fake("t", {
        build: (data, _p, c: BuildContext) => {
          seen.push(c.time)
          return fake("t").build(data, {}, c)
        },
        timeAxis: () => ["2020-01-01T00:00:00Z"],
      }),
    ])
    const { layers } = resolveLayers(
      timed,
      [inst("one", "t")],
      { one: ready(0) },
      {
        ...ctx,
        time: "2020-01-01T00:00:00Z",
      },
    )
    expect(seen).toEqual(["2020-01-01T00:00:00Z"])
    expect(layers[0]!.timeAxis).toEqual(["2020-01-01T00:00:00Z"])
  })

  it("makes layers unpickable in lasso unless the type says otherwise", () => {
    const reg = createRegistry([fake("a"), fake("p", { pickMode: () => "top" })])
    const states = { one: ready(0), two: ready(0) }
    const instances = [inst("one"), inst("two", "p")]
    expect(resolveLayers(reg, instances, states, ctx).groups.map((g) => g.pick)).toEqual([
      "stack",
      "top",
    ])
    const lasso = resolveLayers(reg, instances, states, { ...ctx, interaction: "lasso" })
    expect(lasso.groups.map((g) => g.pick)).toEqual(["none", "top"])
  })
})

describe("resolveLayers caching", () => {
  it("keeps the other group's scene when one layer's opacity changes", () => {
    const states = { one: ready(0), two: ready(5) }
    const params = {}
    const a = [inst("one", "a", { params, opacity: 0.2 }), inst("two", "b", { params })]
    const b = [inst("one", "a", { params, opacity: 0.8 }), inst("two", "b", { params })]
    const first = resolveLayers(registry, a, states, ctx)
    const second = resolveLayers(registry, b, states, ctx)
    expect(second.groups[1]?.scene).toBe(first.groups[1]?.scene)
    expect(second.groups[0]?.scene).not.toBe(first.groups[0]?.scene)
    expect(second.groups[0]?.scene.shapes[0]?.alpha).toBe(0.8)
  })
})

describe("routeHover", () => {
  const { layers } = resolveLayers(
    registry,
    [inst("one"), inst("two", "b")],
    { one: ready(0), two: ready(0) },
    ctx,
  )

  it("yields one block per layer, top-first, keeping the first hit", () => {
    const out = routeHover(layers, [
      { kind: "shape", id: "p1", layer: "two" },
      { kind: "shape", id: "p2", layer: "one" },
      { kind: "shape", id: "p3", layer: "two" },
    ])
    expect(out.map((h) => h.id)).toEqual(["two", "one"])
    expect(out[0]!.hover).toMatchObject({ name: "b:p1" })
  })

  it("throws on a pick without a layer", () => {
    expect(() => routeHover(layers, [{ kind: "shape", id: "p" }])).toThrow()
  })
})
