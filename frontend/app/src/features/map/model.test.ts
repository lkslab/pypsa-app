import { describe, expect, it } from "vitest"
import type { MapPayload } from "@/features/charts"
import type { Board, BoardFigure, ChartRenderResponse } from "@/lib/api/types"
import { buildRows, buildScene, hoverBlocks, type LayerRender } from "./model"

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

const ready = (name: string): LayerRender => ({
  kind: "ready",
  payload: fixture(name) as unknown as MapPayload,
})

const figures = NAMES.map((n, i) =>
  figure(n, (["added", "asked", "adjusted"] as const)[i % 3], i === 0 ? "a wind map" : null),
)
const renders = Object.fromEntries(NAMES.map((n) => [`e-${n}`, ready(n)]))
const rows = (off: string[] = [], alpha: Record<string, number> = {}, r = renders) =>
  buildRows(board(figures), r, off, alpha, false)

describe("buildRows", () => {
  it("lists rows top-first with title, file, origin, legend and default opacity", () => {
    const out = rows()
    expect(out.map((r) => r.entryId)).toEqual([...NAMES].reverse().map((n) => `e-${n}`))
    const last = out[out.length - 1]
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

  it("marks a hidden id and keeps it out of the scene", () => {
    const out = rows(["e-geometry.choropleth"])
    expect(out.find((r) => r.entryId === "e-geometry.choropleth")?.hidden).toBe(true)
    const { scene } = buildScene(out)
    expect(scene.shapes.some((s) => s.id.startsWith("e-geometry.choropleth|"))).toBe(false)
  })

  it("gives a state render state text and no scene", () => {
    const out = rows(
      [],
      {},
      { ...renders, "e-grid.cells": { kind: "state", text: "x is missing" } },
    )
    const row = out.find((r) => r.entryId === "e-grid.cells")
    expect(row).toMatchObject({
      stateText: "x is missing",
      legend: null,
      layer: null,
    })
    expect(buildScene(out).scene.rasters.map((r) => r.id.split("|")[0])).toEqual([
      "e-grid.cells.classes",
    ])
  })

  it("gives a pending render no legend and no state text", () => {
    const out = rows([], {}, { ...renders, "e-grid.cells": { kind: "pending" } })
    const row = out.find((r) => r.entryId === "e-grid.cells")
    expect(row).toMatchObject({ stateText: null, legend: null, layer: null })
  })
})

describe("buildScene", () => {
  it("orders rasters and shapes bottom-to-top with prefixed ids and the union of bounds", () => {
    const out = rows()
    const { scene, bounds } = buildScene(out)
    expect(scene.rasters.map((r) => r.id.split("|")[0])).toEqual([
      "e-grid.cells",
      "e-grid.cells.classes",
    ])
    expect(scene.rasters[0].alpha).toBe(0.8)
    expect(scene.shapes.length).toBeGreaterThan(0)
    const owners = [...new Set(scene.shapes.map((s) => s.id.split("|")[0]))]
    expect(owners[0]).toBe("e-geometry.choropleth")
    expect(owners).not.toContain("e-grid.cells")
    const all = out.map((r) => r.layer!.bounds)
    expect(bounds).toEqual({
      west: Math.min(...all.map((b) => b.west)),
      south: Math.min(...all.map((b) => b.south)),
      east: Math.max(...all.map((b) => b.east)),
      north: Math.max(...all.map((b) => b.north)),
    })
  })

  it("has no bounds when nothing is visible", () => {
    expect(buildScene(rows(NAMES.map((n) => `e-${n}`))).bounds).toBeNull()
  })
})

describe("hoverBlocks", () => {
  it("gives one block per hit layer in panel order and none for a miss", () => {
    const out = rows()
    const cell = {
      kind: "cell",
      id: "e-grid.cells|grid",
      column: 1,
      row: 1,
    } as const
    const region = { kind: "shape", id: "e-geometry.choropleth|0" } as const
    const blocks = hoverBlocks(out, [cell, region])
    expect(blocks.map((b) => b.entryId)).toEqual(["e-geometry.choropleth", "e-grid.cells"])
    expect(blocks[1]).toMatchObject({
      title: "Title grid.cells",
      file: "cells.nc",
    })
    expect(blocks[1].hover.kind).toBe("cell")
    expect(blocks[0].hover.kind).toBe("feature")
    expect(hoverBlocks(out, [{ kind: "shape", id: "e-geometry.choropleth|99999" }])).toEqual([])
    expect(hoverBlocks(out, [{ kind: "shape", id: "nope|0" }])).toEqual([])
  })
})

describe("capacity map layer", () => {
  const name = "capacity_map.capacity_map"
  const out = buildRows(
    board([figure(name, "added", null)]),
    { [`e-${name}`]: ready(name) },
    [],
    {},
    false,
  )

  it("takes its file from the first network", () => {
    const def = fixture(name).definition
    expect(def.source).toBe("capacity_map")
    expect(out[0]!.file).toBe("networks" in def ? def.networks[0] : undefined)
  })

  it("prefixes point ids in buildScene", () => {
    const { scene } = buildScene(out)
    expect(scene.points.length).toBeGreaterThan(0)
    expect(scene.points.every((p) => p.id.startsWith(`e-${name}|`))).toBe(true)
  })
})
