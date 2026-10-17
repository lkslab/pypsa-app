import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"
import { ENTITY_REF_NAME } from "./entity-ref-node"
import { CHART_NAME } from "./chart-node"
import { FIGURE_NAME } from "./figure-node"
import { PLOT_NAME } from "./plot-node"
import { ROW_NAME } from "./row-node"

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

  it("a code cell fence", () => {
    const md = "```{python}\nx = 1\n```"
    expect(roundtrip(md)).toBe(md)
  })

  it("a code cell fence with trailing info-string text", () => {
    const md = "```{python} echo=false\nx = 1\n```"
    expect(roundtrip(md)).toBe(md)
  })

  it("a tilde code cell fence", () => {
    const md = "~~~{python}\nx = 1\n~~~"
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

describe("plot directive", () => {
  it("round trips with only kind and network", () => {
    const md = '::plot{kind="capacity" network="base"}'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a network path carrying a double quote through the attr escaping", () => {
    // A value holding a double quote serializes single-quoted (the chart JSON-attrs rule).
    const md = `::plot{kind="capacity" network='results/"odd".record'}`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips with every frame attr and extra params", () => {
    const md =
      '::plot{kind="capacity" network="base" width="1/2" title="Capacity" subtitle="By carrier" caption="Fig. 1" source="pypsa-eur" carrier="AC" year="2030"}'
    expect(roundtrip(md)).toBe(md)
  })

  /** `fresh` is what the slash menu's Chart item sets to open the pill's params popover on
   *  insertion, editor-only state rather than a directive attr, so it must never round trip
   *  into a saved report (which would reopen the popover on every reload). */
  it("drops fresh from serialized markdown and reparses it as false", () => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.insertContentAt(0, {
      type: PLOT_NAME,
      attrs: { kind: "capacity", network: "base", fresh: true },
    })
    const saved = editorMarkdown(editor)
    editor.destroy()

    expect(saved).toBe('::plot{kind="capacity" network="base"}')

    const reloaded = newReportEditor({ content: saved, editable: true })
    const node = reloaded.getJSON().content?.[0]
    expect(node?.attrs?.fresh).toBe(false)
    reloaded.destroy()
  })
})

describe("figure directive", () => {
  it("round trips without width", () => {
    const md = '::figure{id="fig-1" title="A figure"}'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips with width", () => {
    const md = '::figure{id="fig-1" width="1/2" title="A figure"}'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips an unknown brace attr instead of dropping it", () => {
    const md = '::figure{id="x" note="y"}'
    expect(roundtrip(md)).toBe(md)
  })

  it("keeps an explicitly empty attr, the Findings way of suppressing the bundle title", () => {
    const md = '::figure{id="fig-1" title="" subtitle="" caption="Softer note"}'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a whole Findings block byte for byte", () => {
    const md = [
      "### Storage carries the evening peak",
      "",
      "Batteries discharge 4 GW each evening.",
      "",
      `::figure{id="${"a".repeat(32)}" title="" subtitle="" caption="Winter week."}`,
    ].join("\n")
    expect(roundtrip(md)).toBe(md)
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
    const md =
      `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' title="T" subtitle="S" caption="C" credit="Src" width="1/2" note="n"}`
    expect(roundtrip(md)).toBe(md)
  })

  it("parses into a chart node, not the unknown fallback", () => {
    const editor = newReportEditor({ content: '::chart{source="statistics" networks=\'["a"]\'}', editable: true })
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
    editor.state.doc.descendants(node => {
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

  it("leaves an unquoted id attribute as literal text", () => {
    const md = `:run{id=${RUN_ID}}`
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("leaves a reference carrying an extra attribute as literal text", () => {
    const md = `:run{label="x" id="${RUN_ID}"}`
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("leaves a reference inside a code span literal", () => {
    const md = '`:run{id="x"}`'
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("still parses a plot directive line, not swallowed by the inline tokenizer", () => {
    const md = '::plot{kind="capacity" network="base"}'
    expect(roundtrip(md)).toBe(md)
  })

  /** Regression: `renderMarkdown` must emit the id verbatim, not through `formatAttrs`,
   *  whose escaping (meant for the brace-attrs directive grammar) would turn the literal
   *  backslash into `\\` and break the round trip. */
  it("round trips an id containing a literal backslash byte-identically", () => {
    const md = ':run{id="a\\b"}'
    expect(roundtrip(md)).toBe(md)
  })
})

describe("directive paste", () => {
  it("becomes a plot node when a plot directive line is pasted", () => {
    const editor = newReportEditor({ content: "", editable: true })
    const network = "123e4567-e89b-12d3-a456-426614174000"
    editor.view.pasteText(`::plot{kind="installed_capacity" network="${network}"}`)
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe(PLOT_NAME)
    expect(node?.attrs?.kind).toBe("installed_capacity")
    expect(node?.attrs?.network).toBe(network)
    editor.destroy()
  })

  it("becomes a figure node when a figure directive line is pasted", () => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.view.pasteText('::figure{id="deadbeef"}')
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe(FIGURE_NAME)
    expect(node?.attrs?.id).toBe("deadbeef")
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
    editor.view.pasteText('::plot{kind="capacity" network="base"}')

    const content = editor.getJSON().content
    expect(content).toHaveLength(1)
    expect(content?.[0].type).toBe("paragraph")
    const text = (content?.[0].content ?? []).map(n => ("text" in n ? n.text : "")).join("")
    expect(text).toBe('start ::plot{kind="capacity" network="base"}end')
    editor.destroy()
  })
})

describe("row container", () => {
  it("round trips two children without widths", () => {
    const md =
      ':::row\n\n::plot{kind="capacity" network="base"}\n\n::plot{kind="energy" network="base"}\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips two children with widths", () => {
    const md =
      ':::row\n\n::plot{kind="capacity" network="base" width="1/2"}\n\n::figure{id="fig-1" width="1/2"}\n\n:::'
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

  it("a row with attrs falls through to unknownDirective instead of dropping them", () => {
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

describe("raw HTML", () => {
  it("never survives or executes verbatim", () => {
    const md = "<script>window.__pwned = true</script>"
    const out = roundtrip(md)
    expect(out).not.toContain("<script>")
    expect(out).not.toContain("__pwned")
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

  // The referee wraps a slot's TODO comment over several lines, and its text can
  // carry `<angle brackets>` and a markdown image, which the plain HTML path would
  // read as unknown tags and render as literal prose.
  const WRAPPED_TODO = [
    "<!-- TODO(capacity-map): the fleet -- embed the figure here as",
    "`![<what it shows>](figures/<figure_id>)` using the id it returns,",
    "and follow it with one italic caption line. -->",
  ].join("\n")

  it("round trips a multi-line TODO comment between paragraphs, invisibly", () => {
    const md = ["Above.", "", WRAPPED_TODO, "", "Below."].join("\n")
    expect(roundtrip(md)).toBe(md)

    const editor = newReportEditor({ content: md, editable: true })
    const paragraphs: string[] = []
    editor.state.doc.descendants((node) => {
      if (node.type.name === "paragraph") paragraphs.push(node.textContent)
      return true
    })
    editor.destroy()
    expect(paragraphs).toEqual(["Above.", "Below."])
  })

  it("round trips a multi-line comment between two figure directives", () => {
    const md = ['::figure{id="a"}', "", WRAPPED_TODO, "", '::figure{id="b"}'].join("\n")
    expect(roundtrip(md)).toBe(md)
  })
})

describe("fidelity regressions (review findings)", () => {
  it("a table inside a row does not grow on repeated saves", () => {
    const md = ':::row\n\n| A   | B   |\n| --- | --- |\n| 1   | 2   |\n\n:::'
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
    const md = ':::row\n\n```text\n:::\n```\n\nAfter the fence.\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })

  it("a fenced code block with two consecutive blank lines inside a row round trips byte-stable", () => {
    const md = ':::row\n\n```text\nline1\n\n\nline2\n```\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })

  it("a ~~~ fence containing ::: inside a row survives", () => {
    const md = ':::row\n\n~~~text\n:::\n~~~\n\nAfter the fence.\n\n:::'
    const editor = newReportEditor({ content: md, editable: true })
    const row = editor.getJSON().content?.[0]
    expect(row?.type).toBe("rowContainer")
    const types = (row?.content ?? []).map(child => child.type)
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

  it("a facet attr reaches the node and round trips", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' facet="network"}`
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0].attrs?.facet).toBe("network")
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("a directive attr value with an escaped newline round trips with the real newline in the node", () => {
    const md = '::plot{kind="capacity" network="base" title="line1\\nline2"}'
    const editor = newReportEditor({ content: md, editable: true })
    const plotNode = editor.getJSON().content?.[0]
    expect(plotNode?.attrs?.title).toBe("line1\nline2")
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("attr values with quotes and backslashes round trip through the editor", () => {
    const md = `::figure{id="fig-1" title='say "hi"' caption="a\\\\b"}`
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
      '::plot{kind="capacity" network="base" width="1/2"}',
      "",
      '::figure{id="fig-1" width="1/2"}',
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
