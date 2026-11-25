import { describe, expect, it } from "vitest"
import { resolveTab, tabHref } from "@/workspace/codec"
import { MAP_KIND } from "./kind"

describe("MAP_KIND", () => {
  const desc = { kind: "map", projectId: "p" } as const

  it("identifies a map descriptor", () => {
    expect(MAP_KIND.isDescriptor(desc)).toBe(true)
    expect(MAP_KIND.isDescriptor({ kind: "map" })).toBe(false)
  })

  it("keys on the project and encodes no id", () => {
    expect(MAP_KIND.key(desc)).toBe("p")
    expect(MAP_KIND.encodeId()).toBe("")
  })

  it("accepts only an empty id or one slash", () => {
    expect(MAP_KIND.decodeId("", "p")).toEqual(desc)
    expect(MAP_KIND.decodeId("/", "p")).toEqual(desc)
    expect(MAP_KIND.decodeId("x", "p")).toBeNull()
    expect(MAP_KIND.decodeId("//", "p")).toBeNull()
  })

  it("round-trips /projects/p/map/", () => {
    expect(tabHref(desc)).toBe("/projects/p/map/")
    expect(resolveTab("/projects/p/map/")?.desc).toEqual(desc)
    expect(resolveTab("/projects/p/map")?.desc).toEqual(desc)
  })

  it("has one Layers section carrying the camera, hidden, alpha and panel fields", () => {
    expect(MAP_KIND.sections.map((s) => [s.id, s.label])).toEqual([["layers", "Layers"]])
    expect(MAP_KIND.sections[0].fields.map((f) => f.name)).toEqual(["cam", "off", "alpha", "panel"])
    expect(MAP_KIND.sections[0].unseenLabel).toBe("New layers")
  })

  it("labels its explorer Map", () => {
    expect(MAP_KIND.explorer.label).toBe("Map")
    expect(MAP_KIND.explorer.rowOf({ count: 2 }, "p")).toMatchObject({ desc, label: "Map" })
    expect(MAP_KIND.explorer.actions()).toEqual([])
  })
})
