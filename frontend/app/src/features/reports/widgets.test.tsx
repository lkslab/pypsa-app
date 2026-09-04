/**
 * The reveal rule, on state alone. Which rows exist, and which of them the caret
 * has taken over — the rendering is the pptr harness's job.
 */
import { EditorState } from "@codemirror/state"
import { fireEvent, render } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient } from "@/test/query-harness"
import {
  brokenFences,
  brokenLinesIn,
  computeRows,
  docParse,
  rowDecorations,
  rowsHiddenIn,
  WidgetRegistry,
} from "./widget-registry"
import { WidgetPortals } from "./widgets"

const DOC = [
  "## Capacity",
  "",
  "Prose stays prose.",
  "",
  "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```",
  "",
  "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```",
  "",
  "```chart\nstatistic: supply\nviz: bar\n```",
  "",
].join("\n")

describe("computeRows", () => {
  it("packs adjacent half fences into one row, full into its own", () => {
    const rows = computeRows(DOC)
    expect(rows).toHaveLength(2)
    expect(rows[0].blocks.map((b) => b.statistic)).toEqual(["capex", "opex"])
    expect(rows[1].blocks.map((b) => b.statistic)).toEqual(["supply"])
  })

  it("row ranges cover first fence start to last fence end", () => {
    const [row] = computeRows(DOC)
    expect(DOC.slice(row.from, row.to)).toMatch(/^```chart[\s\S]*opex[\s\S]*```$/)
  })

  it("an unparseable fence never joins a row", () => {
    const rows = computeRows("```chart\nstatistic: nope\n```\n\n```chart\nstatistic: capex\nviz: bar\n```\n")
    expect(rows).toHaveLength(1)
    expect(rows[0].blocks[0].statistic).toBe("capex")
  })

  it("prose between two half fences breaks the row", () => {
    const text = [
      "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```",
      "Not a chart.",
      "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```",
    ].join("\n\n")
    expect(computeRows(text).map((r) => r.blocks.length)).toEqual([1, 1])
  })

  it("keys are stable per content and distinguish identical rows", () => {
    const fence = "```chart\nstatistic: capex\nviz: bar\n```"
    const text = `${fence}\n\n${fence}\n`
    const rows = computeRows(text)
    expect(rows.map((r) => r.key)).toEqual(computeRows(text).map((r) => r.key))
    expect(rows[0].key).not.toBe(rows[1].key)
  })
})

describe("docParse", () => {
  it("parses a document version once, however often it is asked", () => {
    const s = EditorState.create({ doc: DOC })
    expect(docParse(s.doc)).toBe(docParse(s.doc))
    // A caret move carries the same immutable Text, which is the whole point:
    // the reveal rebuilds without reparsing the document.
    const moved = s.update({ selection: { anchor: 4 } }).state
    expect(docParse(moved.doc)).toBe(docParse(s.doc))
  })

  it("reparses once the text actually changes", () => {
    const s = EditorState.create({ doc: DOC })
    const edited = s.update({ changes: { from: 0, insert: "# New\n" } }).state
    expect(docParse(edited.doc)).not.toBe(docParse(s.doc))
    expect(docParse(edited.doc).rows).toHaveLength(2)
  })
})

describe("rowDecorations", () => {
  const state = (doc: string, anchor = 0) =>
    EditorState.create({ doc, selection: { anchor }, extensions: [rowDecorations(new WidgetRegistry())] })

  it("hides every row when the caret is elsewhere", () => {
    const s = state(DOC, 0)
    const rows = computeRows(DOC)
    expect(rowsHiddenIn(s)).toEqual(rows.map((r) => [r.from, r.to]))
  })

  it("reveals the row the caret is inside, both fences of it", () => {
    const rows = computeRows(DOC)
    const inside = rows[0].from + 5
    expect(rowsHiddenIn(state(DOC, inside))).toEqual([[rows[1].from, rows[1].to]])
  })

  it("moving the caret alone rebuilds the reveal", () => {
    const rows = computeRows(DOC)
    const s = state(DOC, 0)
    const moved = s.update({ selection: { anchor: rows[1].from } }).state
    expect(rowsHiddenIn(moved)).toEqual([[rows[0].from, rows[0].to]])
  })
})

describe("brokenFences", () => {
  const state = (doc: string, anchor = 0) =>
    EditorState.create({ doc, selection: { anchor }, extensions: [brokenFences] })

  const BROKEN = "```chart\nstatistic: nonsense\n```"

  it("marks every line of a fence that describes no block", () => {
    expect(brokenLinesIn(state(`## A\n\n${BROKEN}\n`))).toEqual([3, 4, 5])
  })

  it("leaves a fence that parses alone", () => {
    expect(brokenLinesIn(state("```chart\nstatistic: capex\nviz: bar\n```\n"))).toEqual([])
  })

  it("still marks a broken fence the caret is inside", () => {
    const text = `${BROKEN}\n`
    expect(brokenLinesIn(state(text, 12))).toEqual([1, 2, 3])
  })
})

describe("WidgetPortals click-to-reveal", () => {
  const KPIS = [
    "```kpi\nstatistic: capex\nagg: sum\nwidth: 0.5\n```",
    "",
    "```kpi\nstatistic: opex\nagg: sum\nwidth: 0.5\n```",
    "",
  ].join("\n")

  const mounted = () => {
    stubFetch()
    const registry = new WidgetRegistry()
    const [row] = computeRows(KPIS)
    const host = document.createElement("div")
    document.body.appendChild(host)
    registry.mount(row, host)
    const onSource = vi.fn()
    render(
      <QueryClientProvider client={testQueryClient()}>
        <WidgetPortals registry={registry} networkIds={["n1"]} onEditBlock={vi.fn()} onSource={onSource} />
      </QueryClientProvider>,
    )
    return { host, row, onSource }
  }

  it("a mousedown on a tile asks for that block's source", () => {
    const { host, row, onSource } = mounted()
    const tiles = host.querySelectorAll("[data-block]")
    expect(tiles).toHaveLength(2)
    fireEvent.mouseDown(tiles[1])
    expect(onSource).toHaveBeenCalledWith(row, 1)
  })

  it("a mousedown on a toolbar button stays a button press", () => {
    const { host, onSource } = mounted()
    fireEvent.mouseDown(host.querySelector("button")!)
    expect(onSource).not.toHaveBeenCalled()
  })
})

describe("WidgetRegistry", () => {
  it("keeps the snapshot referentially stable between emits", () => {
    const registry = new WidgetRegistry()
    const first = registry.snapshot()
    expect(registry.snapshot()).toBe(first)
    const [row] = computeRows(DOC)
    const el = document.createElement("div")
    registry.mount(row, el)
    const mounted = registry.snapshot()
    expect(mounted).toHaveLength(1)
    expect(registry.snapshot()).toBe(mounted)
    registry.unmount(row.key, el)
    expect(registry.snapshot()).toHaveLength(0)
  })
})
