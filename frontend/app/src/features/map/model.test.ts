import { describe, expect, it, vi } from "vitest"
import type { MapPayload } from "@/features/charts"
import type { Board, BoardFigure, ChartRenderResponse } from "@/lib/api/types"
import type { LayerState } from "./layers/contract"
import { capacityMapType, geometryType, gridType, LAYER_TYPES } from "./layers/registry"
import { resolveLayers, routeHover } from "./layers/resolve"
import { boardInstances, buildRows } from "./model"

const modules = import.meta.glob<ChartRenderResponse>("@/features/charts/gallery/fixtures/*.json", {
  eager: true,
  import: "default",
})
const fixture = (name: string): ChartRenderResponse => {
  const hit = Object.entries(modules).find(([file]) => file.endsWith(`/${name}.json`))
  if (!hit) throw new Error(`no fixture ${name}`)
  return hit[1]
}

const NAMES = [
  "grid.cells",
  "grid.cells.classes",
  "geometry.choropleth",
  "geometry.points",
  "geometry.lines",
] as const

const figure = (name: string, origin: BoardFigure["origin"], gist: string | null): BoardFigure => ({
  entry_id: `e-${name}`,
  title: `Title ${name}`,
  gist,
  origin,
  slug: null,
  definition: fixture(name).definition,
})

const board = (figures: BoardFigure[]): Board => ({
  figures,
  hidden: [],
  name: "Map",
  scope_id: "p",
  scope_kind: "map",
  skipped: [],
  version: "v1",
})

const ready = (name: string): LayerState<unknown> => ({
  kind: "ready",
  data: fixture(name) as unknown as MapPayload,
})

const figures = NAMES.map((n, i) =>
  figure(n, (["added", "asked", "adjusted"] as const)[i % 3], i === 0 ? "a wind map" : null),
)
const states = Object.fromEntries(NAMES.map((n) => [`e-${n}`, ready(n)]))
const ctx = {
  isDark: false,
  time: null,
  selection: new Set<string>(),
  interaction: "pan",
} as const

function resolve(
  off: string[] = [],
  alpha: Record<string, number> = {},
  s: Record<string, LayerState<unknown>> = states,
  fs = figures,
) {
  const b = board(fs)
  const resolved = resolveLayers(LAYER_TYPES, boardInstances(b, off, alpha), s, ctx)
  return { ...resolved, rows: buildRows(b, resolved.layers) }
}
const rows = (...args: Parameters<typeof resolve>) => resolve(...args).rows

describe("boardInstances", () => {
  it("lists instances bottom-first with visibility and opacity from the URL fields", () => {
    const out = boardInstances(board(figures), ["e-geometry.points"], {
      "e-grid.cells": 0.3,
    })
    expect(out.map((i) => i.id)).toEqual(NAMES.map((n) => `e-${n}`))
    expect(out[0]).toMatchObject({
      type: "grid",
      source: { kind: "file", path: "cells.nc" },
      visible: true,
      opacity: 0.3,
    })
    expect(out.find((i) => i.id === "e-geometry.points")).toMatchObject({
      visible: false,
      opacity: undefined,
    })
  })
})

describe("boardInstances caching", () => {
  it("keeps unchanged layers' scenes and skips type.build across opacity changes", () => {
    const b = board(figures)
    const spies = [gridType, geometryType, capacityMapType].map((t) => vi.spyOn(t, "build"))
    try {
      const first = resolveLayers(
        LAYER_TYPES,
        boardInstances(b, [], { "e-grid.cells": 0.3 }),
        states,
        ctx,
      )
      const built = spies.reduce((n, s) => n + s.mock.calls.length, 0)
      expect(built).toBe(NAMES.length)
      const second = resolveLayers(
        LAYER_TYPES,
        boardInstances(b, [], { "e-grid.cells": 0.5 }),
        states,
        ctx,
      )
      expect(spies.reduce((n, s) => n + s.mock.calls.length, 0)).toBe(built)
      expect(second.groups[0]!.scene).not.toBe(first.groups[0]!.scene)
      for (let i = 1; i < NAMES.length; i++)
        expect(second.groups[i]!.scene).toBe(first.groups[i]!.scene)
    } finally {
      for (const s of spies) s.mockRestore()
    }
  })
})

describe("buildRows", () => {
  it("throws when a board entry has no resolved layer", () => {
    const b = board(figures)
    expect(() => buildRows(b, [])).toThrow(/has no resolved layer/)
  })

  it("lists rows top-first with title, file, origin, legend and default opacity", () => {
    const out = rows()
    expect(out.map((r) => r.entryId)).toEqual([...NAMES].reverse().map((n) => `e-${n}`))
    const last = out[out.length - 1]!
    expect(last).toMatchObject({
      title: "Title grid.cells",
      file: "cells.nc",
      origin: "Added from a wind map",
      opacity: 0.8,
      hidden: false,
      stateText: null,
    })
    expect(last.legend?.name).toBeTruthy()
    expect(out.map((r) => r.origin)).toContain("Asked for in chat")
    expect(out.map((r) => r.origin)).toContain("Adjusted in chat")
    const byId = Object.fromEntries(out.map((r) => [r.entryId, r.opacity]))
    expect(byId["e-grid.cells.classes"]).toBe(0.8)
    expect(byId["e-geometry.choropleth"]).toBe(0.75)
    expect(byId["e-geometry.points"]).toBe(1)
    expect(byId["e-geometry.lines"]).toBe(1)
  })

  it("takes an explicit opacity over the default", () => {
    const out = rows([], { "e-grid.cells": 0.3 })
    expect(out.find((r) => r.entryId === "e-grid.cells")?.opacity).toBe(0.3)
  })

  it("marks a hidden id, keeps its legend and leaves it out of the groups", () => {
    const { rows: out, groups } = resolve(["e-geometry.choropleth"])
    const row = out.find((r) => r.entryId === "e-geometry.choropleth")
    expect(row?.hidden).toBe(true)
    expect(row?.legend).not.toBeNull()
    expect(row?.opacity).toBe(0.75)
    expect(groups.map((g) => g.id)).not.toContain("e-geometry.choropleth")
  })

  it("gives a state render state text and no scene", () => {
    const { rows: out, groups } = resolve(
      [],
      {},
      {
        ...states,
        "e-grid.cells": { kind: "state", text: "x is missing" },
      },
    )
    const row = out.find((r) => r.entryId === "e-grid.cells")
    expect(row).toMatchObject({
      stateText: "x is missing",
      legend: null,
      layer: null,
    })
    expect(groups.map((g) => g.id)).not.toContain("e-grid.cells")
  })

  it("gives a pending render no legend and no state text", () => {
    const out = rows([], {}, { ...states, "e-grid.cells": { kind: "pending" } })
    const row = out.find((r) => r.entryId === "e-grid.cells")
    expect(row).toMatchObject({ stateText: null, legend: null, layer: null })
  })

  it("keeps the panel order equal to the reversed group order after a reorder", () => {
    const reordered = [figures[2]!, figures[0]!, figures[4]!, figures[1]!, figures[3]!]
    const { rows: out, groups } = resolve([], {}, states, reordered)
    expect(out.map((r) => r.entryId)).toEqual(groups.map((g) => g.id).reverse())
    expect(groups[0]!.id).toBe(reordered[0]!.entry_id)
  })
})

describe("bounds", () => {
  it("has none when nothing is visible", () => {
    expect(resolve(NAMES.map((n) => `e-${n}`)).bounds).toBeNull()
  })
})

describe("routed hover", () => {
  it("gives two blocks where two layers overlap, and none for a miss or an unknown layer", () => {
    const { layers } = resolve()
    const cell = {
      kind: "cell",
      id: "grid",
      layer: "e-grid.cells",
      column: 1,
      row: 1,
    } as const
    const region = {
      kind: "shape",
      id: "0",
      layer: "e-geometry.choropleth",
    } as const
    const hits = routeHover(layers, [region, cell])
    expect(hits.map((h) => h.id)).toEqual(["e-geometry.choropleth", "e-grid.cells"])
    expect(hits[0]!.hover.kind).toBe("feature")
    expect(hits[1]!.hover.kind).toBe("cell")
    expect(routeHover(layers, [{ ...region, id: "99999" }])).toEqual([])
    expect(routeHover(layers, [{ ...region, layer: "nope" }])).toEqual([])
  })
})

describe("capacity map layer", () => {
  const name = "capacity_map.capacity_map"
  const b = board([figure(name, "added", null)])
  const resolved = resolveLayers(
    LAYER_TYPES,
    boardInstances(b, [], {}),
    { [`e-${name}`]: ready(name) },
    ctx,
  )
  const out = buildRows(b, resolved.layers)

  it("takes its file from the first network", () => {
    const def = fixture(name).definition
    expect(def.source).toBe("capacity_map")
    expect(out[0]!.file).toBe("networks" in def ? def.networks[0] : undefined)
  })

  it("draws points in its own group", () => {
    expect(resolved.groups.map((g) => g.id)).toEqual([`e-${name}`])
    expect(resolved.groups[0]!.scene.points.length).toBeGreaterThan(0)
  })
})
