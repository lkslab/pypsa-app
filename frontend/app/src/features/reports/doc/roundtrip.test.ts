import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"

/** The seam every test in this file exercises: markdown in, markdown out. */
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
    // The table extension pads every cell to a minimum column width, so the
    // fixture is already in that canonical form - round trip is idempotent,
    // not byte-preserving of arbitrary author spacing (no serializer does
    // that for tables).
    const md = "| A   | B   |\n| --- | --- |\n| 1   | 2   |"
    expect(roundtrip(md)).toBe(md)
  })

  it("a fenced code block", () => {
    const md = '```python\nprint("hi")\n```'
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

  it("round trips with every frame attr and extra params", () => {
    const md =
      '::plot{kind="capacity" network="base" width="1/2" title="Capacity" subtitle="By carrier" caption="Fig. 1" source="pypsa-eur" carrier="AC" year="2030"}'
    expect(roundtrip(md)).toBe(md)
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
})
