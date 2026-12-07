import { describe, expect, it, vi } from "vitest"
import type { ChartRenderResponse, ComponentDataResponse, NetworkDetail } from "@/lib/api/types"
import {
  CARRIER_ALIASES,
  buildCarrierMap,
  carrierColor,
  carrierName,
  cssColor,
  displayName,
  hashColor,
} from "./carriers"
import names from "./carrier-names.json"
import { CARRIER_TOKENS } from "./chart-tokens"
import { liftForDark } from "./colour"

const network = (carriers: Record<string, { color?: string | null; nice_name?: string | null }>) =>
  ({ facets: { carriers } }) as unknown as NetworkDetail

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

describe("carrierColor", () => {
  it("lets the record's colour beat the token", () => {
    expect(carrierColor("solar", { solar: { color: "#123abc" } }, false)).toBe("#123abc")
    expect(carrierColor("gas", { gas: { color: "red" } }, false)).toBe("red")
  })

  it("skips a record colour that is not a colour", () => {
    for (const color of ["nan", "None", "", "  ", null, undefined]) {
      expect(carrierColor("solar", { solar: { color } }, false)).toBe(CARRIER_TOKENS.solar.color)
    }
  })

  it("spells matplotlib's one-letter shorthands as CSS names", () => {
    // pypsa-eur colours "HVC to air" `k`: unparsed, it breaks every sankey gradient after it.
    expect(carrierColor("solar", { solar: { color: "k" } }, false)).toBe("black")
    expect(carrierColor("solar", { solar: { color: " r " } }, false)).toBe("red")
  })

  it("never substitutes inherited properties for record colors without CSS.supports", () => {
    vi.stubGlobal("CSS", undefined)
    try {
      expect(cssColor("constructor")).toBe("constructor")
      expect(cssColor("__proto__")).toBe("__proto__")
      expect(cssColor("c")).toBe("#00bfbf")
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it("lets the token beat the hash", () => {
    expect(carrierColor("solar", {}, false)).toBe(CARRIER_TOKENS.solar.color)
    expect(carrierColor("mystery", {}, false)).toBe(hashColor("mystery"))
  })

  it("finds the token case-insensitively and through an alias", () => {
    expect(carrierColor("Lignite", {}, false)).toBe(CARRIER_TOKENS.lignite.color)
    expect(carrierColor("Wind Onshore", {}, false)).toBe(CARRIER_TOKENS.onwind.color)
    expect(carrierColor("Brown Coal", {}, false)).toBe(CARRIER_TOKENS.lignite.color)
  })

  it("falls back from the -Carrier suffix to the bare id at every step", () => {
    expect(carrierColor("solar-Carrier", {}, false)).toBe(CARRIER_TOKENS.solar.color)
    expect(carrierColor("mine-Carrier", { mine: { color: "#abcdef" } }, false)).toBe("#abcdef")
    expect(carrierColor("mystery-Carrier", {}, false)).toBe(hashColor("mystery"))
  })

  it("keeps a record keyed by the suffixed id", () => {
    expect(
      carrierColor("electricity-Carrier", { "electricity-Carrier": { color: "grey" } }, false),
    ).toBe("grey")
  })

  it("lifts a navy on the dark ground only", () => {
    const records = { "Custom demand": { color: "#0a1a3a" } }
    expect(carrierColor("Custom demand", records, false)).toBe("#0a1a3a")
    expect(carrierColor("Custom demand", records, true)).toBe(liftForDark("#0a1a3a"))
    expect(carrierColor("Custom demand", records, true)).not.toBe("#0a1a3a")
    expect(carrierColor("solar", {}, true)).toBe(CARRIER_TOKENS.solar.color)
  })
})

describe("carrierName", () => {
  it("resolves the record's nice_name, then the token, then the raw id", () => {
    expect(carrierName("solar", { solar: { nice_name: "Sun" } })).toBe("Sun")
    expect(carrierName("solar", { solar: { nice_name: null } })).toBe(CARRIER_TOKENS.solar.niceName)
    expect(carrierName("solar", { solar: { nice_name: "" } })).toBe(CARRIER_TOKENS.solar.niceName)
    expect(carrierName("solar", {})).toBe(CARRIER_TOKENS.solar.niceName)
    expect(carrierName("Wind Onshore", {})).toBe(CARRIER_TOKENS.onwind.niceName)
    expect(carrierName("mystery", {})).toBe("Mystery")
    expect(carrierName("foo bar", {})).toBe("Foo bar")
  })

  it("drops the -Carrier suffix from a humanized name", () => {
    expect(carrierName("solar-Carrier", {})).toBe(CARRIER_TOKENS.solar.niceName)
    expect(carrierName("foo bar-Carrier", {})).toBe("Foo bar")
  })
})

describe("display names", () => {
  it.each(names.examples as { name: string; dimension: string; expected: string }[])(
    "$name on $dimension is $expected",
    ({ name, dimension, expected }) => {
      expect(displayName(name, dimension)).toBe(expected)
    },
  )

  it("applies the rules to a record's nice_name and passes the dimension through", () => {
    expect(carrierName("x", { x: { nice_name: "urban central heat" } })).toBe("District heat")
    expect(carrierName("AC", {}, "bus_carrier")).toBe("Electricity")
    expect(carrierName("AC", {})).toBe("AC")
  })
})

describe("CARRIER_ALIASES", () => {
  const fixtures = import.meta.glob<ChartRenderResponse>(
    "@/features/charts/gallery/fixtures/*.json",
    {
      eager: true,
      import: "default",
    },
  )

  /** Every carrier id a fixture draws: the carrier-dimension column values, node ids, leaf names and pie slices. */
  function carrierIds(chart: ChartRenderResponse): string[] {
    const ids = new Set<string>(Object.keys(chart.carriers ?? {}))
    const { data } = chart
    if (data.kind === "table") {
      for (const column of [data.encoding.x, data.encoding.series, data.encoding.facet]) {
        if (column !== "carrier" && column !== "bus_carrier") continue
        const at = data.columns.indexOf(column)
        for (const row of data.rows) if (typeof row[at] === "string") ids.add(row[at])
      }
    } else if (data.kind === "sankey") {
      for (const node of data.nodes) ids.add(node.id)
      for (const link of data.links) ids.add(link.carrier)
    } else if (data.kind === "tree") {
      const walk = (node: typeof data.root) => {
        if (node.dimension === "carrier" || node.dimension === "bus_carrier") ids.add(node.name)
        for (const child of node.children ?? []) walk(child)
      }
      walk(data.root)
    } else if (data.kind === "graph") {
      for (const node of data.nodes) ids.add(node.id)
    } else if (data.kind === "geo") {
      for (const pie of data.pies) for (const slice of pie.slices) ids.add(slice.carrier)
    }
    return [...ids]
  }

  const files = Object.keys(fixtures)
  const seen = new Set(
    Object.values(fixtures)
      .flatMap(carrierIds)
      .flatMap((id) => (id.endsWith("-Carrier") ? [id, id.slice(0, -"-Carrier".length)] : [id]))
      .map((id) => id.toLowerCase()),
  )
  const tokenKeys = new Set(Object.keys(CARRIER_TOKENS).map((id) => id.toLowerCase()))

  it("reads every gallery fixture", () => {
    expect(files.length).toBeGreaterThan(10)
  })

  it.each(Object.entries(CARRIER_ALIASES))(
    "'%s' -> '%s' is hit by a fixture carrier and names a token",
    (alias, target) => {
      expect(alias).toBe(alias.toLowerCase())
      expect(seen.has(alias)).toBe(true)
      expect(tokenKeys.has(alias)).toBe(false)
      expect(CARRIER_TOKENS[target]).toBeDefined()
    },
  )
})

describe("buildCarrierMap", () => {
  it("is empty without inputs", () => {
    expect(buildCarrierMap(undefined, undefined)).toEqual({})
  })

  it("takes facets as records, leaving an unusable colour to the resolver", () => {
    const map = buildCarrierMap(
      network({ coal: { color: "#000", nice_name: "Coal" }, wind: { color: "nan" } }),
      undefined,
    )
    expect(map.coal).toEqual({ color: "#000", nice_name: "Coal" })
    expect(carrierColor("wind", map, false)).toBe(hashColor("wind"))
    expect(carrierName("wind", map)).toBe("Wind")
  })

  it("lets the Carrier table win over facets", () => {
    const map = buildCarrierMap(
      network({ coal: { color: "#000", nice_name: "Coal" } }),
      table(["color", "nice_name"], ["coal"], [["#111", "Hard coal"]]),
    )
    expect(map.coal).toEqual({ color: "#111", nice_name: "Hard coal" })
  })

  it("keeps the facet value when the table cell is empty", () => {
    const map = buildCarrierMap(
      network({ coal: { color: "#000", nice_name: "Coal" } }),
      table(["color", "nice_name"], ["coal"], [["", ""]]),
    )
    expect(map.coal).toEqual({ color: "#000", nice_name: "Coal" })
  })

  it("adds table-only carriers without a colour, so the resolver decides", () => {
    const map = buildCarrierMap(undefined, table(["p_nom"], ["wind", "solar"], [[1], [2]]))
    expect(Object.keys(map)).toEqual(["wind", "solar"])
    expect(carrierColor("wind", map, false)).toBe(hashColor("wind"))
    expect(carrierColor("solar", map, false)).toBe(CARRIER_TOKENS.solar.color)
  })
})
