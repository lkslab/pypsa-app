import { CompletionContext } from "@codemirror/autocomplete"
import { EditorState } from "@codemirror/state"
import { describe, expect, it } from "vitest"
import { slashSource } from "./autocomplete"
import { parseDocument } from "./document"

const complete = (doc: string, pos = doc.length) =>
  slashSource(new CompletionContext(EditorState.create({ doc }), pos, false))

const labels = (doc: string, pos?: number) => complete(doc, pos)!.options.map((o) => o.label)

describe("slashSource", () => {
  it("offers commands for a slash at line start", () => {
    const result = complete("/sup")
    expect(result).not.toBeNull()
    expect(result!.options.map((o) => o.label)).toContain("Chart · Supply")
  })

  it("filters by substring, not subsequence", () => {
    expect(labels("/cap")).toContain("Chart · Capex")
    expect(labels("/cap")).not.toContain("Chart · Prices")
  })

  it("keeps matching across the space in a two-word label", () => {
    expect(labels("/energy b")).toContain("Chart · Energy Balance")
  })

  it("matches the statistic's own name too", () => {
    expect(labels("/energy_balance")).toContain("Chart · Energy Balance")
  })

  it("ignores a slash mid-line", () => {
    expect(complete("see http://x /sup")).toBeNull()
    // A space being legal in the query leaves the line-start anchor as the only guard.
    expect(complete("a sentence with / word")).toBeNull()
  })

  it("gives up on a query long enough to be prose", () => {
    expect(complete("/section of the report we are writing here")).toBeNull()
  })

  it("a chart insert is a full fence, configured as the old menu configured it", () => {
    const supply = complete("/supply")!.options.find((o) => o.label === "Chart · Supply")!
    expect(supply.apply).toBe(
      '```chart\nstatistic: supply\nviz: bar\nwidth: 0.5\nparameters: {"groupby":["carrier"],"nice_names":true}\n```\n\n',
    )
  })

  it("a metric insert is a full fence", () => {
    const supply = complete("/supply")!.options.find((o) => o.label === "Metric · Supply")!
    expect(supply.apply).toBe("```kpi\nstatistic: supply\nagg: sum\nwidth: 0.33\n```\n\n")
  })

  it("a section insert is a heading", () => {
    const section = complete("/sec")!.options.find((o) => o.label === "Section")!
    expect(section.apply).toBe("## New section")
  })

  it("a fence lands clear of the text already on the line, keeping the blocks below it", () => {
    // Accepting replaces only "/sup". Without the blank line the closing ``` would
    // carry the rest of the paragraph, and the scan would swallow the kpi below.
    const doc = "/sup rest of paragraph\n\n```kpi\nstatistic: capex\nagg: sum\n```\n"
    const query = "/sup".length
    const supply = complete(doc, query)!.options.find((o) => o.label === "Chart · Supply")!
    const applied = String(supply.apply) + doc.slice(query)
    const blocks = (parseDocument(applied, { version: 2, sections: [] }).sections ?? []).flatMap(
      (s) => s.blocks ?? [],
    )
    expect(blocks.map((b) => (b.type === "text" ? (b.text ?? "").trim() : b.statistic))).toEqual([
      "supply",
      "rest of paragraph",
      "capex",
    ])
  })
})
