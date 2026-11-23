import { renderHook } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { MapGeoResponse } from "@/lib/api/types"
import type { MapGlyphs } from "../glyphs/glyphs"
import { useLayers, type LayersInput } from "./use-layers"

const geo: MapGeoResponse = {
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: { name: ["A"], bus: ["A"], x: [0], y: [0], country: [null], v_nom: [null] },
  edges: {
    name: [],
    component: [],
    carrier: [],
    loc0: [],
    loc1: [],
    x0: [],
    y0: [],
    x1: [],
    y1: [],
    length: [],
    geometry: [],
  },
}

const glyphs: MapGlyphs = {
  buses: [
    {
      id: "A",
      index: 0,
      location: "A",
      bus: "A",
      position: [0, 0],
      total: 10,
      wedges: [{ carrier: "wind", value: 10 }],
      negTotal: 0,
      negWedges: [],
    },
  ],
  branchValues: null,
  flowValues: null,
  busColorValues: null,
  branchColorValues: null,
  carriers: ["wind"],
}

const OFF = { state: "off" } as const

function inputOf(overrides: Partial<LayersInput> = {}): LayersInput {
  return {
    geo,
    glyphs,
    encoding: {
      resolutions: { size: OFF, buscolor: OFF, width: OFF, branchcolor: OFF, flow: OFF },
      scale: 1,
      grouped: true,
      splitActive: false,
      mono: false,
      busColormap: "viridis",
      branchColormap: "viridis",
    },
    selection: new Set(),
    selectedBranch: null,
    hidden: new Set(),
    viewBounds: null,
    colorFor: () => "#112233",
    geometry: false,
    theme: "light",
    nameFor: (c) => c,
    hiddenCarriers: new Set(),
    ...overrides,
  }
}

describe("useLayers", () => {
  it("rebuilds only the legend when a legend-only input changes, only the scene for a scene-only one", () => {
    const base = inputOf()
    const { result, rerender } = renderHook((input: LayersInput) => useLayers(input), {
      initialProps: base,
    })
    const first = result.current
    expect(first.scene.points.map((p) => p.id)).toEqual(["A"])
    expect(first.legend.entries.map((e) => e.name)).toEqual(["wind"])

    const upper = (c: string) => c.toUpperCase()
    rerender({ ...base, nameFor: upper })
    expect(result.current.scene).toBe(first.scene)
    expect(result.current.legend).not.toBe(first.legend)
    expect(result.current.legend.entries[0]!.name).toBe("WIND")

    const renamed = result.current
    rerender({ ...base, nameFor: upper, selection: new Set(["A"]) })
    expect(result.current.legend).toBe(renamed.legend)
    expect(result.current.scene).not.toBe(renamed.scene)
    expect(result.current.scene.points[0]!.ring).toBe(true)
  })

  it("keeps both when the encoding object is rebuilt with the same fields, as useEncoding does every render", () => {
    const base = inputOf()
    const { result, rerender } = renderHook((input: LayersInput) => useLayers(input), {
      initialProps: base,
    })
    const first = result.current
    rerender({ ...base, encoding: { ...base.encoding } })
    expect(result.current.scene).toBe(first.scene)
    expect(result.current.legend).toBe(first.legend)
  })
})

describe("useLayers without a payload", () => {
  it("yields an empty scene that still carries the hidden set, and a legend without content", () => {
    const { result } = renderHook(() =>
      useLayers(inputOf({ geo: null, glyphs: null, hidden: new Set(["Line:"]) })),
    )
    expect(result.current.scene).toEqual({
      points: [],
      lines: [],
      rasters: [],
      shapes: [],
      hidden: new Set(["Line:"]),
    })
    expect(result.current.legend.hasContent).toBe(false)
  })
})
