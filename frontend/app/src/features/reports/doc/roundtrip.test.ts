import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"
import { ENTITY_REF_NAME } from "./entity-ref-node"
import { CHART_NAME } from "./chart-node"
import { ROW_NAME } from "./row-node"
import { OPAQUE_NAME } from "./opaque-block"

/** The seam every test in this file exercises, markdown in, markdown out. */
function roundtrip(md: string): string {
  const editor = newReportEditor({ content: md, editable: true })
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

describe("prose round trip", () => {
  it("headings", () => {
    const md = "## Section\n\n### Subsection"
    expect(roundtrip(md)).toBe(md)
  })

  it("paragraphs", () => {
    const md = "First paragraph.\n\nSecond paragraph."
    expect(roundtrip(md)).toBe(md)
  })

  it("a bullet list", () => {
    const md = "- one\n- two\n- three"
    expect(roundtrip(md)).toBe(md)
  })

  it("an ordered list", () => {
    const md = "1. one\n2. two\n3. three"
    expect(roundtrip(md)).toBe(md)
  })

  it("a GFM table", () => {
    // The table extension pads every cell to a minimum column width, so the fixture is
    // already in that canonical form, round trip is idempotent, not byte-preserving of
    // arbitrary author spacing.
    const md = "| A   | B   |\n| --- | --- |\n| 1   | 2   |"
    expect(roundtrip(md)).toBe(md)
  })

  it("a fenced code block", () => {
    const md = '```python\nprint("hi")\n```'
    expect(roundtrip(md)).toBe(md)
  })

  it.each([
    ["a {python} fence", "```{python}\nx = 1\n```", "{python}"],
    [
      "a {python} fence with trailing info text",
      "```{python} echo=false\nx = 1\n```",
      "{python} echo=false",
    ],
    ["a tilde {python} fence", "~~~{python}\nx = 1\n~~~", "{python}"],
  ])("%s is a plain code block, info string kept", (_name, md, language) => {
    const editor = newReportEditor({ content: md, editable: true })
    const block = editor.getJSON().content?.[0]
    editor.destroy()
    expect(block?.type).toBe("codeBlock")
    expect(block?.attrs?.language).toBe(language)
    expect(roundtrip(md)).toBe(md)
  })

  it("a tilde fence", () => {
    const md = "~~~python\nx = 1\n~~~"
    expect(roundtrip(md)).toBe(md)
  })

  it("a four-backtick fence", () => {
    const md = "````python\nx = 1\n````"
    expect(roundtrip(md)).toBe(md)
  })

  it("a tilde fence keeps a run of blank lines in its body", () => {
    const md = "~~~python\nx = 1\n\n\n\ny = 2\n~~~"
    expect(roundtrip(md)).toBe(md)
  })

  it("an image", () => {
    const md = "![alt text](https://example.com/img.png)"
    expect(roundtrip(md)).toBe(md)
  })

  it("a relative workdir image keeps its path as written", () => {
    const md = "![caption](figures/x.png)"
    const editor = newReportEditor({ content: md, editable: true, projectId: "p1" })
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("a link", () => {
    const md = "See [the docs](https://example.com) for more."
    expect(roundtrip(md)).toBe(md)
  })

  it("bold, italic and inline code", () => {
    const md = "This is **bold**, this is *italic*, this is `code`."
    expect(roundtrip(md)).toBe(md)
  })

  it("a horizontal rule (divider)", () => {
    const md = "Above.\n\n---\n\nBelow."
    expect(roundtrip(md)).toBe(md)
  })
})

describe("callouts", () => {
  const kinds = ["NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION"]

  for (const kind of kinds) {
    it(`round trips a ${kind} callout`, () => {
      const md = `> [!${kind}]\n> Some callout body text.`
      expect(roundtrip(md)).toBe(md)
    })
  }

  it("still round trips a plain blockquote (not an alert)", () => {
    const md = "> Just a quote, no marker."
    expect(roundtrip(md)).toBe(md)
  })
})

describe("retired directives", () => {
  /** `::plot` and `::figure` no longer have nodes, so an old report keeps its lines
   *  byte-identical through the opaque fallback instead of losing them. */
  it.each([
    '::plot{kind="capacity" network="base"}',
    '::figure{id="fig-1" width="1/2" title="A figure"}',
  ])("round trips %s as an unknown directive", (md) => {
    expect(roundtrip(md)).toBe(md)
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0]?.type).toBe(OPAQUE_NAME)
    editor.destroy()
  })
})

describe("chart directive", () => {
  it("round trips a statistics definition and its title", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"installed_capacity"}' title="Capacity"}`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a special source without a form", () => {
    const md = `::chart{source="cost_treemap" networks='["a.record"]'}`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a network path holding } and a quote", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a}b\\'c.record"]'}`
    expect(roundtrip(md)).toBe(md)
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0]?.attrs?.networks).toBe(`["a}b'c.record"]`)
    editor.destroy()
  })

  it("round trips every frame attr and an unknown brace attr", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' title="T" subtitle="S" caption="C" credit="Src" width="1/2" note="n"}`
    expect(roundtrip(md)).toBe(md)
  })

  it("parses into a chart node, not the unknown fallback", () => {
    const editor = newReportEditor({
      content: '::chart{source="statistics" networks=\'["a"]\'}',
      editable: true,
    })
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe(CHART_NAME)
    expect(node?.attrs?.source).toBe("statistics")
    expect(node?.attrs?.networks).toBe('["a"]')
    editor.destroy()
  })

  it("becomes a chart node when a chart directive line is pasted", () => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.view.pasteText('::chart{source="statistics"}')
    expect(editor.getJSON().content?.[0]?.type).toBe(CHART_NAME)
    editor.destroy()
  })
})

describe("entity references", () => {
  const RUN_ID = "11111111-1111-4111-8111-111111111111"
  const NETWORK_ID = "22222222-2222-4222-8222-222222222222"
  const REPORT_ID = "33333333-3333-4333-8333-333333333333"

  /** The `entityRef` nodes in a parsed document, for asserting a directive stayed literal
   *  text instead of becoming a node. */
  function entityRefNodes(md: string): unknown[] {
    const editor = newReportEditor({ content: md, editable: true })
    const nodes: unknown[] = []
    editor.state.doc.descendants((node) => {
      if (node.type.name === ENTITY_REF_NAME) nodes.push(node)
    })
    editor.destroy()
    return nodes
  }

  it("round trips a run reference inline", () => {
    const md = `Capacities from :run{id="${RUN_ID}"} on the grid.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a network reference inline", () => {
    const md = `See :network{id="${NETWORK_ID}"} for details.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a report reference inline", () => {
    const md = `Based on :report{id="${REPORT_ID}"}.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips two references in one paragraph", () => {
    const md = `Compare :run{id="${RUN_ID}"} against :run{id="${NETWORK_ID}"}.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a reference inside a bullet", () => {
    const md = `- See :run{id="${RUN_ID}"} for the numbers.`
    expect(roundtrip(md)).toBe(md)
  })

  it("leaves an id-less run reference as literal text", () => {
    const md = ":run{}"
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("leaves an unrecognized single-colon directive as literal text", () => {
    const md = ':task{id="x"}'
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("leaves a reference without an id attribute as literal text", () => {
    const md = ':run{other="x"}'
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("re-quotes a bare id on save", () => {
    expect(roundtrip(`:run{id=${RUN_ID}}`)).toBe(`:run{id="${RUN_ID}"}`)
  })

  it("leaves a reference inside a code span literal", () => {
    const md = '`:run{id="x"}`'
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("still parses a chart directive line, not swallowed by the inline tokenizer", () => {
    const md = '::chart{source="statistics"}'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips an id holding a quote and a backslash", () => {
    const md = `:network{id='a"b\\\\c'}`
    expect(roundtrip(md)).toBe(md)
    const editor = newReportEditor({ content: md, editable: true })
    const ids: unknown[] = []
    editor.state.doc.descendants((node) => {
      if (node.type.name === ENTITY_REF_NAME) ids.push(node.attrs.id)
    })
    editor.destroy()
    expect(ids).toEqual(['a"b\\c'])
  })

  it("saves a bare-value chart attr quoted", () => {
    expect(roundtrip("::chart{title=x}")).toBe('::chart{title="x"}')
  })
})

describe("directive paste", () => {
  it("becomes a chart node when a chart directive line is pasted", () => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.view.pasteText('::chart{source="statistics"}')
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe(CHART_NAME)
    expect(node?.attrs?.source).toBe("statistics")
    editor.destroy()
  })

  it("leaves a plain sentence as a paragraph", () => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.view.pasteText("Just a plain sentence.")
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe("paragraph")
    editor.destroy()
  })

  /** Regression: the PasteRule matcher only ever sees the pasted substring, not the whole
   *  paragraph, so a naive `^...$` match would fire mid-sentence too and split the
   *  surrounding prose around a new block node. It must stay plain text unless the paste
   *  replaces a whole block's content. */
  it("stays plain text when a directive is pasted alongside other prose in the same paragraph", () => {
    const editor = newReportEditor({ content: "start end", editable: true })
    // Doc position 1 is the start of the paragraph's text content; "start " is 6 characters,
    // so 7 lands the cursor right before "end".
    editor.commands.setTextSelection(1 + 6)
    editor.view.pasteText('::chart{source="statistics"}')

    const content = editor.getJSON().content
    expect(content).toHaveLength(1)
    expect(content?.[0].type).toBe("paragraph")
    const text = (content?.[0].content ?? []).map((n) => ("text" in n ? n.text : "")).join("")
    expect(text).toBe('start ::chart{source="statistics"}end')
    editor.destroy()
  })
})

describe("row container", () => {
  it("round trips two children without widths", () => {
    const md = ':::row\n\n::chart{source="statistics"}\n\n::chart{source="statistics"}\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips two children with widths", () => {
    const md =
      ':::row\n\n::chart{source="statistics" width="1/2"}\n\n::chart{source="statistics" width="1/2"}\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips nested prose inside a row", () => {
    const md = ":::row\n\nSome prose inside the row.\n\nAnother paragraph.\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  /** A row of two genuinely empty paragraphs, what the slash menu's Row item inserts.
   *  Checks both columns survive a save/reload round trip. */
  function rowColumnsAfterSaveReload(children: object[]): unknown[] | undefined {
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.insertContentAt(0, { type: ROW_NAME, content: children })
    const saved = editorMarkdown(editor)
    editor.destroy()

    const reloaded = newReportEditor({ content: saved, editable: true })
    const row = reloaded.getJSON().content?.find((node) => node.type === ROW_NAME)
    reloaded.destroy()
    return row?.content
  }

  it("keeps both columns when a slash-inserted row's two children are both empty", () => {
    const content = rowColumnsAfterSaveReload([{ type: "paragraph" }, { type: "paragraph" }])
    expect(content).toHaveLength(2)
    expect(content?.[0]).toEqual({ type: "paragraph" })
    expect(content?.[1]).toEqual({ type: "paragraph" })
  })

  it("keeps both columns when only one of the two children is empty", () => {
    const content = rowColumnsAfterSaveReload([
      { type: "paragraph", content: [{ type: "text", text: "a" }] },
      { type: "paragraph" },
    ])
    expect(content).toHaveLength(2)
    expect(content?.[1]).toEqual({ type: "paragraph" })
  })

  it("keeps both columns when the empty one is a heading, not a paragraph", () => {
    const content = rowColumnsAfterSaveReload([
      { type: "heading", attrs: { level: 2 } },
      { type: "paragraph", content: [{ type: "text", text: "a" }] },
    ])
    expect(content).toHaveLength(2)
    expect(content?.[0]).toEqual({ type: "heading", attrs: { level: 2 } })
  })
})

describe("unknown directives", () => {
  it("preserves an unknown leaf directive verbatim", () => {
    const md = '::widget{name="thing" flag=raw}'
    expect(roundtrip(md)).toBe(md)
  })

  it("preserves an unknown leaf directive with no attrs", () => {
    const md = "::widget"
    expect(roundtrip(md)).toBe(md)
  })

  it("preserves an unknown container directive verbatim", () => {
    const md = ":::note\n\nSome nested content.\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a row with attrs falls through to opaqueBlock instead of dropping them", () => {
    const md = ':::row{width="1/2"}\n\nprose\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })
})

describe("heading levels beyond H2/H3", () => {
  it("round trips an H1", () => {
    const md = "# Title"
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips an H4", () => {
    const md = "#### Detail"
    expect(roundtrip(md)).toBe(md)
  })

  it("renders an H5 heading as an actual h5, not h1", () => {
    const editor = newReportEditor({ content: "##### five", editable: true })
    expect(editor.getHTML()).toContain("<h5")
    editor.destroy()
  })
})

describe("html comment lines", () => {
  it("round trips a refs comment", () => {
    const md = "<!-- refs: targets.csv abc -->"
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a z:extra comment", () => {
    const md = '<!-- z:extra reason="x" -->'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips both alongside prose, byte-identical", () => {
    const md = [
      "## Report",
      "",
      "<!-- refs: targets.csv abc -->",
      "",
      "Intro paragraph.",
      "",
      '<!-- z:extra reason="x" -->',
    ].join("\n")
    expect(roundtrip(md)).toBe(md)
  })
})

describe("fidelity regressions (review findings)", () => {
  it("a table inside a row does not grow on repeated saves", () => {
    const md = ":::row\n\n| A   | B   |\n| --- | --- |\n| 1   | 2   |\n\n:::"
    const once = roundtrip(md)
    expect(once).toBe(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("a table mid-document reaches a fixed point after one save", () => {
    const md = "Above.\n\n| A   | B   |\n| --- | --- |\n| 1   | 2   |\n\nBelow."
    const once = roundtrip(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("a fenced code block containing ::: inside a row is not treated as the closing marker", () => {
    const md = ":::row\n\n```text\n:::\n```\n\nAfter the fence.\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a fenced code block with two consecutive blank lines inside a row round trips byte-stable", () => {
    const md = ":::row\n\n```text\nline1\n\n\nline2\n```\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a ~~~ fence containing ::: inside a row survives", () => {
    const md = ":::row\n\n~~~text\n:::\n~~~\n\nAfter the fence.\n\n:::"
    const editor = newReportEditor({ content: md, editable: true })
    const row = editor.getJSON().content?.[0]
    expect(row?.type).toBe("rowContainer")
    const types = (row?.content ?? []).map((child) => child.type)
    expect(types).toContain("codeBlock")
    expect(types).toContain("paragraph")
    editor.destroy()
  })

  it("a stray '::: junk' line inside a row does not close it early", () => {
    const md = ":::row\n\n::: junk not a real close\n\nprose\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a line with four colons does not corrupt container scanning", () => {
    const md = ":::row\n\n:::: not a real marker\n\nprose\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a directive attr value with an escaped newline round trips with the real newline in the node", () => {
    const md = '::chart{source="statistics" title="line1\\nline2"}'
    const editor = newReportEditor({ content: md, editable: true })
    const chartNode = editor.getJSON().content?.[0]
    expect(chartNode?.attrs?.title).toBe("line1\nline2")
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("a facet attr reaches the node and round trips", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' facet="network"}`
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0].attrs?.facet).toBe("network")
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("fold and marks attrs reach the node and round trip", () => {
    const md = `::chart{source="statistics" form="duration_curve" networks='["a.record"]' fold="3" marks='{"mean":true}'}`
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0].attrs?.fold).toBe("3")
    expect(editor.getJSON().content?.[0].attrs?.marks).toBe('{"mean":true}')
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("style and echarts attrs reach the node and round trip", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' style='{"legend":"right"}' echarts='{"animation":false}'}`
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0].attrs?.style).toBe('{"legend":"right"}')
    expect(editor.getJSON().content?.[0].attrs?.echarts).toBe('{"animation":false}')
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("attr values with quotes and backslashes round trip through the editor", () => {
    const md = `::chart{source="statistics" title='say "hi"' caption="a\\\\b"}`
    expect(roundtrip(md)).toBe(md)
  })

  it("a row nested inside a row round trips", () => {
    const md = ":::row\n\n:::row\n\nInner prose.\n\n:::\n\nOuter prose.\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("CRLF input round trips as LF", () => {
    const md = "## Heading\r\n\r\nParagraph one.\r\n\r\nParagraph two."
    const expected = "## Heading\n\nParagraph one.\n\nParagraph two."
    expect(roundtrip(md)).toBe(expected)
  })

  it("an empty row reaches a fixed point", () => {
    const md = ":::row\n\n:::"
    const once = roundtrip(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("an empty callout reaches a fixed point", () => {
    const md = "> [!NOTE]"
    const once = roundtrip(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("a mixed document is idempotent across repeated saves", () => {
    const md = [
      "## Report",
      "",
      "Intro paragraph.",
      "",
      "> [!WARNING]",
      "> Careful.",
      "",
      ":::row",
      "",
      '::chart{source="statistics" width="1/2"}',
      "",
      '::chart{source="statistics" width="1/2"}',
      "",
      ":::",
      "",
      "| A   | B   |",
      "| --- | --- |",
      "| 1   | 2   |",
    ].join("\n")
    const once = roundtrip(md)
    const twice = roundtrip(once)
    expect(twice).toBe(once)
  })
})
