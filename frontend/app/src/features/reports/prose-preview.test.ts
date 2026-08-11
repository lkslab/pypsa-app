/**
 * The prose reveal, on state alone. Which markers the field hides and what it
 * styles, per caret position — the rendering is the pptr harness's job.
 */
import { markdown } from "@codemirror/lang-markdown"
import { EditorState } from "@codemirror/state"
import { describe, expect, it } from "vitest"
import { proseDecorationsIn, prosePreviewField } from "./prose-preview"

const state = (doc: string, anchor = 0) =>
  EditorState.create({ doc, selection: { anchor }, extensions: [markdown(), prosePreviewField] })

const hiddenText = (s: EditorState) =>
  proseDecorationsIn(s)
    .filter((d) => d.kind === "hidden")
    .map((d) => s.doc.sliceString(d.from, d.to))

describe("prose preview", () => {
  it("hides bold markers when the caret is outside the run", () => {
    const s = state("The **coal** exit.\n", 0)
    expect(hiddenText(s)).toEqual(["**", "**"])
    expect(proseDecorationsIn(s).find((d) => d.kind === "styled")).toMatchObject({
      from: 6,
      to: 10,
      class: "cm-rp-strong",
    })
  })

  it("shows the markers when the caret is inside", () => {
    const doc = "The **coal** exit.\n"
    expect(hiddenText(state(doc, doc.indexOf("coal")))).toEqual([])
  })

  it("styles italics and inline code the same way", () => {
    expect(hiddenText(state("An *aside* here.\n"))).toEqual(["*", "*"])
    expect(hiddenText(state("Call `capex` now.\n"))).toEqual(["`", "`"])
  })

  it("styles a heading line and hides its marker", () => {
    const s = state("## Capacity\n\nProse.\n", 20)
    const decos = proseDecorationsIn(s)
    expect(decos.some((d) => d.kind === "hidden" && s.doc.sliceString(d.from, d.to) === "## ")).toBe(true)
    expect(decos.some((d) => d.class === "cm-rp-h2")).toBe(true)
  })

  it("reveals the whole heading line as soon as the caret is on it", () => {
    const doc = "## Capacity\n\nProse.\n"
    for (let anchor = 0; anchor <= doc.indexOf("\n"); anchor++) {
      expect(hiddenText(state(doc, anchor))).toEqual([])
    }
  })

  it("leaves a marker-shaped line that is not a heading alone", () => {
    // The dialect needs the space, so `##Capacity` is prose whatever lezer calls it.
    expect(proseDecorationsIn(state("##Capacity\n"))).toEqual([])
  })

  it("leaves a heading marker that is not at line start alone", () => {
    // The dialect anchors on the line, so a quoted or indented `## ` is prose to
    // document.ts and to the reading view. Styling it would promise a section
    // nothing puts in the contents rail.
    // The caret sits on the last line, so nothing is revealed by the caret alone.
    const quoted = "> ## Quoted\n\nProse.\n"
    const indented = "  ## Indented\n\nProse.\n"
    expect(proseDecorationsIn(state(quoted, quoted.length))).toEqual([])
    expect(proseDecorationsIn(state(indented, indented.length))).toEqual([])
  })

  it("replaces a list dash with a bullet, and gives it back at the caret", () => {
    const s = state("- coal\n- gas\n", 3)
    expect(proseDecorationsIn(s).filter((d) => d.kind === "widget")).toEqual([
      { from: 0, to: 1, kind: "widget" },
      { from: 7, to: 8, kind: "widget" },
    ])
    expect(proseDecorationsIn(state("- coal\n- gas\n", 0))).toEqual([{ from: 7, to: 8, kind: "widget" }])
  })

  it("bullets only a dash that starts its line", () => {
    // The reading view renders a nested dash as literal text, so live preview must too.
    const s = state("- a\n  - b\n", 3)
    expect(proseDecorationsIn(s)).toEqual([{ from: 0, to: 1, kind: "widget" }])
  })

  it("never decorates inside a chart fence", () => {
    expect(proseDecorationsIn(state("```chart\nstatistic: capex\nviz: bar\n```\n", 0))).toEqual([])
  })

  it("leaves a revealed fence undecorated too", () => {
    const doc = "```chart\nstatistic: **capex**\nviz: bar\n```\n"
    expect(proseDecorationsIn(state(doc, doc.indexOf("capex")))).toEqual([])
  })

  it("moving the caret alone rebuilds the reveal", () => {
    const doc = "The **coal** exit.\n"
    const moved = state(doc, 0).update({ selection: { anchor: doc.indexOf("coal") } }).state
    expect(hiddenText(moved)).toEqual([])
  })

  it("survives empty and degenerate marker runs", () => {
    for (const doc of ["****\n", "``\n", "## \n", "**\n", "*\n", "- \n"]) {
      expect(() => proseDecorationsIn(state(doc))).not.toThrow()
    }
  })
})
