import { describe, expect, it } from "vitest"
import { CHART_NAME } from "./chart-node"
import { editorMarkdown, newReportEditor } from "./editor"
import { OPAQUE_NAME } from "./opaque-block"

function roundtrip(md: string): string {
  const editor = newReportEditor({ content: md, editable: true })
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

describe("opaque block", () => {
  it.each([
    ["an unknown leaf directive", '::x{a="1"}'],
    ["an unknown container", ":::note\n\nSome nested content.\n\n:::"],
    ["a row with attrs", ':::row{cols="2"}\n\nprose\n\n:::'],
    ["a single-line comment", "<!-- refs: targets.csv abc -->"],
    ["a three-line comment", "<!-- one\ntwo\nthree -->"],
    ["a div block", "<div>\nhello\n</div>"],
    ["a script block", "<script>window.__pwned = true</script>"],
    ["a block between prose", "Before.\n\n<!-- note -->\n\nAfter."],
  ])("round trips %s byte-identical", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it("types the blocks as opaqueBlock and renders no script element", () => {
    const md = "<script>window.__pwned = true</script>"
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0]?.type).toBe(OPAQUE_NAME)
    expect(editor.view.dom.querySelector("script")).toBeNull()
    editor.destroy()
  })

  it("leaves a ::chart line to the chart node, inside a row too", () => {
    const line = '::chart{source="statistics" form="bar"}'
    for (const md of [line, `:::row\n\n${line}\n\n:::`]) {
      const editor = newReportEditor({ content: md, editable: true })
      const top = editor.getJSON().content?.[0]
      const node = top?.type === "rowContainer" ? top.content?.[0] : top
      expect(node?.type).toBe(CHART_NAME)
      expect(editorMarkdown(editor)).toBe(md)
      editor.destroy()
    }
  })
})
