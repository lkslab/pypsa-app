/** `tests/fixtures/directives.json`, the cases pytest reads too: both grammars must agree on every one. */
import { describe, expect, it } from "vitest"
import { chartDirective } from "@/features/charts/attrs"
import type { ChartDefinition } from "@/lib/api/types"
import { chartLine, chartLineAttrs, chartNodeAttrs } from "@/features/reports/doc/chart-node"
import directives from "@fixtures/directives.json"
import chartPartDefinitions from "@fixtures/chart_part_definitions.json"

import {
  formatAttrs,
  formatEntityRef,
  formatLeafLine,
  parseAttrs,
  parseEntityRef,
  parseLeafLine,
} from "."

type Attrs = Record<string, string>

interface Fixtures {
  attrs: { src: string; attrs: Attrs; canonical: string }[]
  leaves: { line: string; name: string; attrs: Attrs; canonical: string }[]
  refs: { text: string; kind: string; id: string; canonical: string }[]
  literals: string[]
  charts: { line: string; attrs: Attrs; definition: Record<string, unknown>; frame: Attrs }[]
}

// The inferred JSON type unions every case's attr keys as optional undefined; this is the shape the cases have.
const fixtures = directives as unknown as Fixtures

const KINDS = ["run", "network", "report"]

const galleries = Object.entries(
  import.meta.glob<{ directive: string }>("@/features/charts/gallery/fixtures/*.json", {
    eager: true,
    import: "default",
  }),
).map(([file, payload]) => ({
  name: file.split("/").pop() as string,
  directive: payload.directive,
}))

/** The editor's serialization of a directive line: through the node attrs and back out. */
const reserialized = (line: string): string =>
  chartLine(chartLineAttrs(chartNodeAttrs(parseLeafLine(line)!.attrs)))

describe("attrs", () => {
  it.each(fixtures.attrs)("$src", ({ src, attrs, canonical }) => {
    expect(parseAttrs(src)).toEqual(attrs)
    expect(Object.keys(parseAttrs(src))).toEqual(Object.keys(attrs))
    expect(formatAttrs(attrs)).toBe(canonical)
    expect(parseAttrs(canonical)).toEqual(attrs)
  })
})

describe("leaves", () => {
  it.each(fixtures.leaves)("$line", ({ line, name, attrs, canonical }) => {
    expect(parseLeafLine(line)).toEqual({ name, attrs, raw: line.trim() })
    expect(formatLeafLine(name, attrs)).toBe(canonical)
  })
})

describe("refs", () => {
  it.each(fixtures.refs)("$text", ({ text, kind, id, canonical }) => {
    expect(parseEntityRef(text, KINDS)).toMatchObject({ kind, id, raw: text })
    expect(formatEntityRef(kind, id)).toBe(canonical)
    expect(parseEntityRef(canonical, KINDS)).toMatchObject({ kind, id })
  })

  it.each(fixtures.literals)("%s stays literal", (text) => {
    expect(parseEntityRef(text, KINDS)).toBeNull()
  })
})

describe("chart lines", () => {
  it.each(fixtures.charts)("the backend's line is the editor's: $line", ({ line, attrs }) => {
    expect(parseLeafLine(line)?.attrs).toEqual(attrs)
    expect(reserialized(line)).toBe(line)
  })

  // The definitions are what the backend sends in a `ChartPart` (`chart_part_definitions.json`).
  it.each(fixtures.charts)("chartDirective writes the backend's line: $line", (c) => {
    const definition = (chartPartDefinitions as Record<string, unknown>)[
      c.line
    ] as unknown as ChartDefinition
    expect(chartDirective(definition, c.frame)).toBe(c.line)
  })

  it("covers the gallery fixtures", () => {
    expect(galleries.length).toBeGreaterThan(0)
  })

  it.each(galleries)("the gallery directive $name is the editor's line", ({ directive }) => {
    expect(reserialized(directive)).toBe(directive)
  })
})
