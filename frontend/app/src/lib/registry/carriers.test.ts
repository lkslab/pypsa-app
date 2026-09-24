import { describe, expect, it, vi } from "vitest"
import { buildCarrierMap, cssColor, hashColor } from "./carriers"
import type { ComponentDataResponse, NetworkResponse } from "@/lib/api/client"

const network = (carriers: Record<string, { color?: string; nice_name?: string }>) =>
  ({ facets: { carriers } }) as unknown as NetworkResponse

const table = (columns: string[], index: string[], data: unknown[][]) =>
  ({ columns, index, data }) as unknown as ComponentDataResponse

describe("hashColor", () => {
  it("is stable for the same name", () => {
    expect(hashColor("coal")).toBe(hashColor("coal"))
  })

  it("returns a valid hue", () => {
    for (const name of ["", "wind", "AC", "solar rooftop", "💡"]) {
      const hue = Number(/hsl\((\d+),/.exec(hashColor(name))![1])
      expect(hue).toBeGreaterThanOrEqual(0)
      expect(hue).toBeLessThan(360)
    }
  })

  it("separates different names", () => {
    expect(hashColor("coal")).not.toBe(hashColor("wind"))
  })
})

describe("buildCarrierMap", () => {
  it("is empty without inputs", () => {
    expect(buildCarrierMap(undefined, undefined)).toEqual({})
  })

  it("takes facets, hashing an unusable color", () => {
    const map = buildCarrierMap(network({ coal: { color: "#000", nice_name: "Coal" }, wind: { color: "nan" } }), undefined)
    expect(map.coal).toEqual({ color: "#000", niceName: "Coal" })
    expect(map.wind).toEqual({ color: hashColor("wind"), niceName: "wind" })
  })

  it("lets the Carrier table win over facets", () => {
    const map = buildCarrierMap(
      network({ coal: { color: "#000", nice_name: "Coal" } }),
      table(["color", "nice_name"], ["coal"], [["#111", "Hard coal"]]),
    )
    expect(map.coal).toEqual({ color: "#111", niceName: "Hard coal" })
  })

  it("keeps the facet value when the table cell is empty", () => {
    const map = buildCarrierMap(
      network({ coal: { color: "#000", nice_name: "Coal" } }),
      table(["color", "nice_name"], ["coal"], [["", ""]]),
    )
    expect(map.coal).toEqual({ color: "#000", niceName: "Coal" })
  })

  it("adds table-only carriers with a hashed fallback", () => {
    const map = buildCarrierMap(undefined, table(["p_nom"], ["wind"], [[1]]))
    expect(map.wind).toEqual({ color: hashColor("wind"), niceName: "wind" })
  })

  it("spells matplotlib's one-letter shorthands as CSS names", () => {
    const map = buildCarrierMap(
      network({ oil: { color: "k" } }),
      table(["color"], ["HVC to air", "coal"], [["k"], ["r"]]),
    )
    expect(map.oil.color).toBe("black")
    expect(map["HVC to air"].color).toBe("black")
    expect(map.coal.color).toBe("red")
  })
})

describe("cssColor", () => {
  it("passes hex, functional and named colours through", () => {
    expect(cssColor("#abc")).toBe("#abc")
    expect(cssColor(" hsl(95, 55%, 50%) ")).toBe("hsl(95, 55%, 50%)")
    expect(cssColor("forestgreen")).toBe("forestgreen")
  })

  it("rejects the empty and pandas spellings of nothing", () => {
    expect(cssColor("")).toBeNull()
    expect(cssColor("nan")).toBeNull()
    expect(cssColor("None")).toBeNull()
    expect(cssColor(undefined)).toBeNull()
  })

  it("rejects a colour the browser cannot parse when it can tell", () => {
    const supports = vi.fn((_prop: string, value: string) => value !== "tab:blue")
    vi.stubGlobal("CSS", { supports })
    try {
      expect(cssColor("tab:blue")).toBeNull()
      expect(cssColor("k")).toBe("black")
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
