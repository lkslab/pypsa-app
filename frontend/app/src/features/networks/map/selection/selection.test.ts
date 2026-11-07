import { describe, expect, it } from "vitest"
import type { MapGeoResponse } from "@/lib/api/types"
import { EMPTY_MAP_GEO } from "@/test/query-harness"
import type { MapGlyphs } from "../glyphs/glyphs"
import {
  branchKeyOf,
  clear,
  click,
  inspectorTargetOf,
  lasso,
  parseBranch,
  resolvePick,
  searchHits,
  toggle,
} from "./selection"

const geo: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  locations: {
    name: ["Bus A", "bus b"],
    bus: ["A", "B"],
    x: [0, 1],
    y: [0, 1],
    country: [null, null],
    v_nom: [null, null],
  },
  edges: {
    name: ["L1", "K1"],
    component: ["Line", "Link"],
    carrier: [null, "H2"],
    loc0: ["Bus A", "Bus A"],
    loc1: ["bus b", "bus b"],
    x0: [0, 0],
    y0: [0, 0],
    x1: [1, 1],
    y1: [1, 1],
    length: [1, 1],
    geometry: [null, null],
  },
}

const glyphs: MapGlyphs = {
  buses: [
    {
      id: "Bus A",
      index: 0,
      location: "Bus A",
      bus: "A",
      position: [0, 0],
      total: 1,
      wedges: [],
      negTotal: 0,
      negWedges: [],
    },
    {
      id: "bus b",
      index: 1,
      location: "bus b",
      bus: "B",
      position: [1, 1],
      total: 1,
      wedges: [],
      negTotal: 0,
      negWedges: [],
    },
  ],
  branchValues: null,
  flowValues: null,
  busColorValues: null,
  branchColorValues: null,
  carriers: [],
}

describe("toggle", () => {
  it("flips a key's membership without mutating the set it was given", () => {
    const before = new Set(["a"])
    expect(toggle(before, "b")).toEqual(new Set(["a", "b"]))
    expect(toggle(before, "a")).toEqual(new Set())
    expect(before).toEqual(new Set(["a"]))
  })
})

describe("click", () => {
  it("without shift replaces the selection with just this location", () => {
    const sel = click(new Set(["a", "b"]), "c", false)
    expect(sel).toEqual(new Set(["c"]))
  })

  it("with shift toggles a location on", () => {
    const sel = click(new Set(["a"]), "b", true)
    expect(sel).toEqual(new Set(["a", "b"]))
  })

  it("with shift toggles a location off", () => {
    const sel = click(new Set(["a", "b"]), "b", true)
    expect(sel).toEqual(new Set(["a"]))
  })

  it("never mutates the set it was given", () => {
    const before = new Set(["a"])
    const snapshot = new Set(before)
    click(before, "b", true)
    expect(before).toEqual(snapshot)
  })
})

describe("lasso", () => {
  it("without shift adds the caught locations", () => {
    const sel = lasso(new Set(["a"]), ["b", "c"], false)
    expect(sel).toEqual(new Set(["a", "b", "c"]))
  })

  it("with shift removes the caught locations instead", () => {
    const sel = lasso(new Set(["a", "b", "c"]), ["b", "c"], true)
    expect(sel).toEqual(new Set(["a"]))
  })

  it("never mutates the set it was given", () => {
    const before = new Set(["a"])
    const snapshot = new Set(before)
    lasso(before, ["b"], false)
    expect(before).toEqual(snapshot)
  })
})

describe("clear", () => {
  it("returns the empty selection", () => {
    expect(clear()).toEqual(new Set())
    expect(clear()).toBe(clear())
  })
})

describe("branchKeyOf / parseBranch", () => {
  it("round trips a branch through its key", () => {
    const branch = { component: "Line", name: "l1" }
    expect(branchKeyOf(branch)).toBe("Line:l1")
    expect(parseBranch(branchKeyOf(branch))).toEqual(branch)
  })

  it("parses the empty string to null", () => {
    expect(parseBranch("")).toBeNull()
  })

  it("returns null for a key with no separator", () => {
    expect(parseBranch("nocolon")).toBeNull()
  })
})

describe("resolvePick", () => {
  it("resolves a point pick to its bus glyph", () => {
    expect(resolvePick({ kind: "point", id: "bus b" }, glyphs, geo)).toEqual({
      kind: "bus",
      glyph: glyphs.buses[1],
    })
  })

  it("resolves a line pick to its edge index, component and name", () => {
    expect(resolvePick({ kind: "line", id: "Link:K1" }, glyphs, geo)).toEqual({
      kind: "edge",
      index: 1,
      component: "Link",
      name: "K1",
    })
  })

  it("returns null for an unknown id of either kind", () => {
    expect(resolvePick({ kind: "point", id: "nope" }, glyphs, geo)).toBeNull()
    expect(resolvePick({ kind: "line", id: "Line:nope" }, glyphs, geo)).toBeNull()
    expect(resolvePick({ kind: "line", id: "nocolon" }, glyphs, geo)).toBeNull()
  })
})

describe("searchHits", () => {
  it("matches case-insensitively on a substring and returns every hit in geo order", () => {
    expect(searchHits(geo, "BUS")).toEqual(["Bus A", "bus b"])
    expect(searchHits(geo, " b ")).toEqual(["Bus A", "bus b"])
    expect(searchHits(geo, "a")).toEqual(["Bus A"])
  })

  it("returns nothing for a blank query", () => {
    expect(searchHits(geo, "")).toEqual([])
    expect(searchHits(geo, "   ")).toEqual([])
  })
})

describe("inspectorTargetOf", () => {
  it("resolves one selected location to its bus index", () => {
    expect(inspectorTargetOf(new Set(["bus b"]), null, glyphs, geo)).toEqual({
      kind: "bus",
      index: 1,
    })
  })

  it("resolves several locations to a set", () => {
    expect(inspectorTargetOf(new Set(["Bus A", "bus b"]), null, glyphs, geo)).toEqual({
      kind: "set",
      locations: ["Bus A", "bus b"],
    })
  })

  it("prefers a branch over an empty selection, and a selection over a branch", () => {
    const branch = { component: "Line", name: "L1" }
    expect(inspectorTargetOf(new Set(), branch, glyphs, geo)).toEqual({ kind: "branch", index: 0 })
    expect(inspectorTargetOf(new Set(["Bus A"]), branch, glyphs, geo)).toEqual({
      kind: "bus",
      index: 0,
    })
  })

  it("returns null for nothing selected or a selection geo no longer has", () => {
    expect(inspectorTargetOf(new Set(), null, glyphs, geo)).toBeNull()
    expect(inspectorTargetOf(new Set(["gone"]), null, glyphs, geo)).toBeNull()
    expect(
      inspectorTargetOf(new Set(), { component: "Line", name: "gone" }, glyphs, geo),
    ).toBeNull()
  })
})
