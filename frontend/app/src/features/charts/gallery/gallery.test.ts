import { describe, expect, it } from "vitest"
import type { ChartDefinition, ChartRenderResponse } from "@/lib/api/types"
import { renderFixtureSvg } from "./ssr"

type Source = ChartDefinition["source"]
type FormOf<S extends Source> = Extract<ChartDefinition, { source: S }>["form"]

/** Every (source, form) the union declares; the type holds this table to the union in both directions. */
const DECLARED = {
  statistics: ["bar", "stacked_bar", "line", "area", "duration_curve", "heatmap"],
  attribute: ["bar", "line", "heatmap"],
  sankey: ["sankey"],
  cost_treemap: ["cost_treemap"],
  capacity_map: ["capacity_map"],
  conversion_graph: ["conversion_graph"],
} as const satisfies { [S in Source]: readonly FormOf<S>[] }

/** Compiles only while no declared form is missing from `DECLARED`. */
type Missing = { [S in Source]: Exclude<FormOf<S>, (typeof DECLARED)[S][number]> }[Source]
const NONE_MISSING: [Missing] extends [never] ? true : never = true
void NONE_MISSING

const modules = import.meta.glob<ChartRenderResponse>("./fixtures/*.json", {
  eager: true,
  import: "default",
})
const fixtures = Object.entries(modules).map(([file, payload]) => ({
  name: file.replace("./fixtures/", "").replace(/\.json$/, ""),
  payload,
}))

describe("gallery fixtures", () => {
  it("cover every (source, form) the definition union declares", () => {
    const present = new Set(
      fixtures.map(({ payload }) => `${payload.definition.source}.${payload.definition.form}`),
    )
    const declared = Object.entries(DECLARED).flatMap(([source, forms]) =>
      (forms as readonly string[]).map((form) => `${source}.${form}`),
    )
    expect(declared.filter((key) => !present.has(key))).toEqual([])
  })

  describe.each(fixtures)("$name", ({ payload }) => {
    it.each(["light", "dark"] as const)("renders an SVG in %s", async (mode) => {
      const svg = await renderFixtureSvg(payload, mode)
      expect(svg.length).toBeGreaterThan(0)
      expect(svg.startsWith("<svg")).toBe(true)
      expect(svg.includes("<path") || svg.includes("<rect")).toBe(true)
    })
  })
})
