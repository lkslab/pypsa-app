import { describe, expect, it } from "vitest"
import { MAX_RADIUS_PX, MAX_WIDTH_PX, type Bounds } from "@/components/map"
import type { ChannelResolution } from "../encoding/model"
import type { BusGlyph, MapGlyphs } from "../glyphs/glyphs"
import { buildLegend, type LegendInput } from "./legend"
import type { LayerEncoding } from "./scene"

const OFF: ChannelResolution = { state: "off" }

function active(
  name: string,
  unit: string | null,
  signed = false,
  label: string | null = null,
): ChannelResolution {
  return {
    state: "active",
    ref: { kind: "statistic", name },
    entry: {
      kind: "statistic",
      ref: `s:${name}`,
      name,
      unit,
      dtype: "numeric",
      signed,
      time_varying: false,
      location: "statistic",
      aggregation: null,
      default: null,
      label,
      description: null,
    },
  }
}

const encoding: LayerEncoding = {
  resolutions: { size: OFF, buscolor: OFF, width: OFF, branchcolor: OFF, flow: OFF },
  scale: 1,
  grouped: true,
  splitActive: false,
  mono: false,
  busColormap: "viridis",
  branchColormap: "viridis",
}

function encodingOf(
  overrides: Omit<Partial<LayerEncoding>, "resolutions"> & {
    resolutions?: Partial<LayerEncoding["resolutions"]>
  },
): LayerEncoding {
  return {
    ...encoding,
    ...overrides,
    resolutions: { ...encoding.resolutions, ...overrides.resolutions },
  }
}

/** Two buses in `VIEW` (totals 100 and 40) and one outside it (total 400). */
const VIEW: Bounds = { west: -1, south: -1, east: 11, north: 1 }

function bus(
  id: string,
  index: number,
  position: readonly [number, number],
  total: number,
): BusGlyph {
  return {
    id,
    index,
    location: id,
    bus: id,
    position,
    total,
    wedges: [{ carrier: "wind", value: total }],
    negTotal: 0,
    negWedges: [],
  }
}

function glyphsOf(overrides: Partial<MapGlyphs> = {}): MapGlyphs {
  return {
    buses: [bus("A", 0, [0, 0], 100), bus("B", 1, [10, 0], 40), bus("C", 2, [100, 50], 400)],
    branchValues: null,
    flowValues: null,
    busColorValues: null,
    branchColorValues: null,
    carriers: ["wind", "solar"],
    ...overrides,
  }
}

const EMPTY: MapGlyphs = {
  buses: [],
  branchValues: null,
  flowValues: null,
  busColorValues: null,
  branchColorValues: null,
  carriers: [],
}

const colorFor = (c: string): string => ({ wind: "#112233", solar: "#445566" })[c] ?? "gray"
const nameFor = (c: string): string => ({ wind: "Wind power", solar: "Solar PV" })[c] ?? c

function inputOf(overrides: Partial<LegendInput> = {}): LegendInput {
  return {
    glyphs: glyphsOf(),
    encoding,
    viewBounds: VIEW,
    colorFor,
    nameFor,
    hiddenCarriers: new Set(),
    ...overrides,
  }
}

describe("buildLegend entries", () => {
  it("lists the size table's carriers with their names, colours and hidden flags while grouped", () => {
    const { entries } = buildLegend(inputOf({ hiddenCarriers: new Set(["solar"]) }))
    expect(entries).toEqual([
      { carrier: "wind", name: "Wind power", color: "#112233", hidden: false },
      { carrier: "solar", name: "Solar PV", color: "#445566", hidden: true },
    ])
  })

  it("labels a carrier without a name by its key, and the empty carrier as 'No carrier'", () => {
    const { entries } = buildLegend(
      inputOf({
        glyphs: glyphsOf({ carriers: ["wind", "", "gas"] }),
        nameFor: (c) => (c === "wind" ? "Wind power" : ""),
      }),
    )
    expect(entries.map((e) => e.name)).toEqual(["Wind power", "No carrier", "gas"])
    expect(entries[1]).toMatchObject({ carrier: "", color: "gray", hidden: false })
  })

  it("lists nothing when the glyphs are not grouped by carrier", () => {
    expect(buildLegend(inputOf({ encoding: encodingOf({ grouped: false }) })).entries).toEqual([])
  })
})

describe("buildLegend references", () => {
  const sized = encodingOf({
    resolutions: { size: active("optimal_capacity", "MW"), width: active("capacity", "MW") },
  })

  it("steps the largest in-view total and the largest branch magnitude down the 1-2-5 ladder", () => {
    const { references } = buildLegend(
      inputOf({ encoding: sized, glyphs: glyphsOf({ branchValues: [-4, 1] }) }),
    )
    // In view the max total is 100, so the ladder floors of 100 and 25 are 100 and 20.
    expect(references.circles.map((c) => c.value)).toEqual([100, 20])
    expect(references.circles[0]!.radiusPx).toBeCloseTo(MAX_RADIUS_PX)
    expect(references.circles[1]!.radiusPx).toBeCloseTo(MAX_RADIUS_PX * Math.sqrt(0.2))
    // The branch magnitude is 4, whose ladder floor is 2.
    expect(references.line).toEqual({ value: 2, widthPx: expect.any(Number) })
    expect(references.line!.widthPx).toBeCloseTo(MAX_WIDTH_PX * Math.sqrt(0.5))
  })

  it("shows circles only for an active size channel and a line only for an active width channel", () => {
    const glyphs = glyphsOf({ branchValues: [-4, 1] })
    const sizeOnly = buildLegend(
      inputOf({ glyphs, encoding: encodingOf({ resolutions: { size: active("x", "MW") } }) }),
    )
    expect(sizeOnly.references.circles).toHaveLength(2)
    expect(sizeOnly.references.line).toBeNull()
    const widthOnly = buildLegend(
      inputOf({ glyphs, encoding: encodingOf({ resolutions: { width: active("x", "MW") } }) }),
    )
    expect(widthOnly.references.circles).toEqual([])
    expect(widthOnly.references.line?.value).toBe(2)
  })

  it("keeps the reference cell within [0.5, 1] of the ladder, picking values whose map-scale radii fit it", () => {
    // At scale 2 the cell stays at scale 1, so the references cap at a quarter of the max total: 25 -> 20 and 5.
    const large = buildLegend(inputOf({ encoding: encodingOf({ ...sized, scale: 2 }) }))
    expect(large.maxRadiusPx).toBe(MAX_RADIUS_PX)
    expect(large.references.circles.map((c) => c.value)).toEqual([20, 5])
    // At scale 0.25 the cell is at scale 0.5, so the references reach four times the max total: 400 -> 200 and 100.
    const small = buildLegend(inputOf({ encoding: encodingOf({ ...sized, scale: 0.25 }) }))
    expect(small.maxRadiusPx).toBe(MAX_RADIUS_PX / 2)
    expect(small.references.circles.map((c) => c.value)).toEqual([200, 100])
  })
})

describe("buildLegend colorbars", () => {
  it("draws one bar per colour channel with values, over that channel's own data range", () => {
    const encodingBoth = encodingOf({
      resolutions: {
        buscolor: active("marginal_price", "currency", false, "Marginal price"),
        branchcolor: active("capacity_factor", null, false, "Capacity factor"),
      },
      busColormap: "plasma",
    })
    const { colorbars } = buildLegend(
      inputOf({
        encoding: encodingBoth,
        glyphs: glyphsOf({ busColorValues: [10, null, 30], branchColorValues: [2, 8] }),
      }),
    )
    expect(colorbars).toEqual([
      {
        label: "Marginal price",
        unit: "currency",
        min: 10,
        max: 30,
        gradient: expect.stringContaining("linear-gradient"),
      },
      {
        label: "Capacity factor",
        unit: "",
        min: 2,
        max: 8,
        gradient: expect.stringContaining("linear-gradient"),
      },
    ])
  })

  it("draws no bar for a colour channel whose values have not arrived", () => {
    const { colorbars } = buildLegend(
      inputOf({ encoding: encodingOf({ resolutions: { buscolor: active("x", "MW") } }) }),
    )
    expect(colorbars).toEqual([])
  })
})

describe("buildLegend labels", () => {
  it("takes the title, units and labels from the catalog entries, empty for an off channel", () => {
    const legend = buildLegend(
      inputOf({
        encoding: encodingOf({
          resolutions: {
            size: active("optimal_capacity", "MW", false, "Optimal capacity"),
            width: active("capacity", "MVA", false, "Capacity"),
            branchcolor: active("loading", null, false, "Loading"),
            flow: active("transmission", "MWh"),
          },
          splitActive: true,
        }),
      }),
    )
    expect(legend).toMatchObject({
      title: "Optimal capacity",
      busUnit: "MW",
      branchUnit: "MVA",
      branchLabel: "Capacity",
      branchColorLabel: "Loading",
      branchColorUnit: "",
      flowUnit: "MWh",
      split: true,
    })
    const off = buildLegend(inputOf())
    expect(off).toMatchObject({
      title: "",
      busUnit: "",
      branchUnit: "",
      branchLabel: null,
      branchColorLabel: null,
      flowUnit: "",
      split: false,
    })
  })

  it("has content once anything is listed, and none for an empty map", () => {
    expect(buildLegend(inputOf({ glyphs: EMPTY })).hasContent).toBe(false)
    expect(buildLegend(inputOf({ glyphs: { ...EMPTY, carriers: ["wind"] } })).hasContent).toBe(true)
    expect(
      buildLegend(
        inputOf({
          glyphs: EMPTY,
          encoding: encodingOf({ resolutions: { size: active("x", "MW") } }),
        }),
      ).hasContent,
    ).toBe(false)
    expect(
      buildLegend(
        inputOf({
          encoding: encodingOf({ grouped: false, resolutions: { size: active("x", "MW") } }),
        }),
      ).hasContent,
    ).toBe(true)
  })
})
